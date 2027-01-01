# app.py
import google.protobuf.message_factory
if not hasattr(google.protobuf.message_factory.MessageFactory, "GetPrototype"):
    google.protobuf.message_factory.MessageFactory.GetPrototype = (
        lambda self, descriptor: google.protobuf.message_factory.GetMessageClass(descriptor)
    
    )
import os
os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"

from flask import Flask, render_template, Response, jsonify
import cv2
import numpy as np
import mediapipe as mp
from keras.models import load_model
import os
import threading
import time
import base64
from datetime import datetime
import json
from flask import request
from pathlib import Path

app = Flask(__name__)

# Global variables
model = None
SESSIONS_DIR = 'sessions'
current_session = None
cap = None
is_running = False
detection_thread = None
frame_check_threshold = 20
closed_frames = 0
alarm_on = False
current_frame = None
detection_status = {
    "face_detected": False,
    "eyes_closed": 0,
    "drowsiness_level": 0,
    "alert_active": False,
    "last_update": "",
}
logs = []
PROFILES_FILE = Path('data/profiles.json')

PROFILES_FILE.parent.mkdir(exist_ok=True)

# Initialize MediaPipe Face Mesh
mp_face_mesh = mp.solutions.face_mesh
face_mesh = mp_face_mesh.FaceMesh(static_image_mode=False, max_num_faces=1, refine_landmarks=True)

# Eye landmark indices for MediaPipe
LEFT_EYE = [33, 160, 158, 133, 153, 144]
RIGHT_EYE = [362, 385, 387, 263, 373, 380]

# Settings
IMG_SIZE = (64, 64)

# EAR / calibration settings
ear_baseline = None      # this person's normal open-eye EAR (set during calibration)
calib_samples = []
CALIB_FRAMES = 40        # ~1.5 seconds of open eyes at the start
CLOSED_RATIO = 0.65      # ratio below this -> closed
OPEN_RATIO = 0.80        # ratio above this -> open (in between, the CNN decides)

class Session:
    def __init__(self):
        self.start_time = datetime.utcnow()
        self.session_id = self.start_time.strftime('%Y%m%d_%H%M%S')
        self.data = []
        self.is_recording = True
        
    def add_frame_data(self, data):
        if self.is_recording:
            frame_data = {
                'timestamp': datetime.utcnow().isoformat(),
                'face_detected': data['face_detected'],
                'eyes_closed': data['eyes_closed'],
                'drowsiness_level': data['drowsiness_level'],
                'alert_active': data['alert_active']
            }
            self.data.append(frame_data)
    
    def stop(self):
        self.is_recording = False
        self.save()
    
    def save(self):
        if not os.path.exists(SESSIONS_DIR):
            os.makedirs(SESSIONS_DIR)
        
        filepath = os.path.join(SESSIONS_DIR, f'session_{self.session_id}.json')
        with open(filepath, 'w') as f:
            json.dump({
                'session_id': self.session_id,
                'start_time': self.start_time.isoformat(),
                'frames': self.data
            }, f)


def load_detection_model():
    global model
    
    # Check if model file exists and try different extensions
    model_paths = ['model/drowsiness_model.keras', 'model/drowsiness_model.h5']
    model_path = None

    for path in model_paths:
        if os.path.exists(path):
            model_path = path
            break

    if model_path is None:
        add_to_log("ERROR: Model file not found!")
        return False

    try:
        add_to_log(f"Loading model from: {model_path}")
        model = load_model(model_path)
        add_to_log("Model loaded successfully!")
        return True
    except Exception as e:
        add_to_log(f"Error loading model: {str(e)}")
        return False

def add_to_log(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logs.append({"timestamp": timestamp, "message": message})
    
    # Keep only the last 100 log entries
    if len(logs) > 100:
        logs.pop(0)
    
    print(f"[{timestamp}] {message}")


# ---------------------------------------------------------------------------
# Eye-state helpers (EAR + CNN hybrid)
# ---------------------------------------------------------------------------
def eye_aspect_ratio(lm, idx, w, h):
    """Eyelid opening relative to eye width. Independent of eye size."""
    p = [np.array([lm[i].x * w, lm[i].y * h]) for i in idx]
    v1 = np.linalg.norm(p[1] - p[5])
    v2 = np.linalg.norm(p[2] - p[4])
    hz = np.linalg.norm(p[0] - p[3])
    return (v1 + v2) / (2.0 * hz + 1e-6)


def enhance(eye_rgb):
    """CLAHE on the brightness channel to help in dim light."""
    lab = cv2.cvtColor(eye_rgb, cv2.COLOR_RGB2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4)).apply(l)
    return cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2RGB)


def cnn_open_prob(rgb_frame, lm, w, h):
    """Average 'open' probability from the CNN over both eyes."""
    probs = []
    for idx in (LEFT_EYE, RIGHT_EYE):
        xs = [int(lm[i].x * w) for i in idx]
        ys = [int(lm[i].y * h) for i in idx]
        cx, cy = (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
        half = int((max(xs) - min(xs)) * 0.75)
        crop = rgb_frame[max(0, cy - half):min(h, cy + half),
                         max(0, cx - half):min(w, cx + half)]
        if crop.size == 0:
            continue
        crop = cv2.resize(enhance(crop), IMG_SIZE) / 255.0
        probs.append(float(model.predict(np.expand_dims(crop, 0), verbose=0)[0][0]))
    return sum(probs) / len(probs) if probs else 1.0


def process_frame():
    global current_frame, closed_frames, alarm_on, detection_status, ear_baseline, calib_samples
    
    if cap is None or not cap.isOpened():
        return
        
    ret, frame = cap.read()
    if not ret:
        add_to_log("Failed to grab frame from webcam")
        return
        
    # Create a copy for display
    display_frame = frame.copy()
    h, w, _ = frame.shape
    
    # Process with MediaPipe
    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    results = face_mesh.process(rgb_frame)
    
    # Update face detection status
    face_detected = results.multi_face_landmarks is not None
    detection_status["face_detected"] = face_detected
    detection_status["last_update"] = datetime.now().strftime("%H:%M:%S")
    
    if face_detected:
        eyes_closed = 0
        lm = results.multi_face_landmarks[0].landmark

        # Average EAR of both eyes
        ear = (eye_aspect_ratio(lm, LEFT_EYE, w, h) +
               eye_aspect_ratio(lm, RIGHT_EYE, w, h)) / 2

        # Calibrate to this person's normal open-eye EAR
        if ear_baseline is None:
            calib_samples.append(ear)
            ratio = 1.0
            cv2.putText(display_frame, "Calibrating - keep eyes open",
                        (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
            if len(calib_samples) >= CALIB_FRAMES:
                ear_baseline = float(np.median(calib_samples))
                add_to_log(f"Calibrated open-eye EAR: {ear_baseline:.3f}")
        else:
            ratio = ear / ear_baseline

        # Decide open / closed
        if ratio < CLOSED_RATIO:
            closed = True
        elif ratio > OPEN_RATIO:
            closed = False
            if ear_baseline is not None:   # slowly adapt to lighting / pose
                ear_baseline = 0.98 * ear_baseline + 0.02 * ear
        else:
            # ambiguous zone -> let the CNN decide
            closed = cnn_open_prob(rgb_frame, lm, w, h) < 0.5

        label = "Closed" if closed else "Open"
        color = (0, 0, 255) if closed else (0, 255, 0)
        eyes_closed = 2 if closed else 0

        # Draw a box around each eye
        for idx in (LEFT_EYE, RIGHT_EYE):
            xs = [int(lm[i].x * w) for i in idx]
            ys = [int(lm[i].y * h) for i in idx]
            cv2.rectangle(display_frame, (min(xs) - 8, min(ys) - 8),
                          (max(xs) + 8, max(ys) + 8), color, 2)

        cv2.putText(display_frame, f"{label}  EAR {ear:.2f}  ratio {ratio:.2f}",
                    (10, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
        
        # Update eye state
        detection_status["eyes_closed"] = eyes_closed
        
        if eyes_closed == 2:
            closed_frames += 1
        else:
            closed_frames = 0
            
        # Update drowsiness level
        drowsiness_level = min(100, int((closed_frames / frame_check_threshold) * 100))
        detection_status["drowsiness_level"] = drowsiness_level
        
        # Display counter for closed frames
        cv2.putText(display_frame, f"Closed frames: {closed_frames}/{frame_check_threshold}", 
                  (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
                  
        # Check for drowsiness alert
        if closed_frames >= frame_check_threshold:
            # Display alert
            cv2.putText(display_frame, "DROWSINESS DETECTED!", 
                      (int(w/2) - 160, 50), cv2.FONT_HERSHEY_SIMPLEX, 
                      1.0, (0, 0, 255), 3)
                      
            # Add a red overlay
            overlay = display_frame.copy()
            cv2.rectangle(overlay, (0, 0), (w, h), (0, 0, 255), -1)
            cv2.addWeighted(overlay, 0.2, display_frame, 0.8, 0, display_frame)
            
            detection_status["alert_active"] = True
            
            # Log alert if not already alarming
            if not alarm_on:
                alarm_on = True
                add_to_log("ALERT: Drowsiness detected!")
        else:
            alarm_on = False
            detection_status["alert_active"] = False
    else:
        # No face detected
        detection_status["eyes_closed"] = 0
        detection_status["drowsiness_level"] = 0
        detection_status["alert_active"] = False
        
        # Reset counters
        closed_frames = 0
        alarm_on = False
        
        # Add text to display frame
        cv2.putText(display_frame, "No Face Detected", 
                  (int(w/2) - 100, int(h/2)), 
                  cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
    
    # Encode the frame as JPEG
    _, buffer = cv2.imencode('.jpg', display_frame)
    current_frame = buffer.tobytes()

def generate_frames():
    while is_running:
        if current_frame is not None:
            yield (b'--frame\r\n'
                   b'Content-Type: image/jpeg\r\n\r\n' + current_frame + b'\r\n')
        time.sleep(0.03)  # ~30 FPS

def run_detection_thread():
    global is_running, cap, closed_frames, ear_baseline, calib_samples
    
    add_to_log("Detection thread started")
    closed_frames = 0
    ear_baseline = None      # re-calibrate every time detection starts
    calib_samples = []
    
    while is_running:
        process_frame()
        time.sleep(0.03)  # ~30 FPS
    
    add_to_log("Detection thread stopped")

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/video_feed')
def video_feed():
    return Response(generate_frames(),
                    mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/start_detection')
def start_detection():
    global is_running, cap, detection_thread, current_session
    
    app.logger.info("Start detection endpoint called")  # Debug log
    
    if is_running:
        app.logger.info("Detection already running")  # Debug log
        return jsonify({"status": "already_running"})
    
    try:
        # Load model if not loaded
        if model is None:
            if not load_detection_model():
                app.logger.error("Failed to load model")  # Debug log
                return jsonify({"status": "error", "message": "Failed to load model"})
        
        # Initialize video capture
        if cap is None:
            cap = cv2.VideoCapture(0)
            if not cap.isOpened():
                app.logger.error("Could not open webcam")  # Debug log
                return jsonify({"status": "error", "message": "Could not open webcam"})
        
        is_running = True
        current_session = Session()
        
        # Start detection thread
        detection_thread = threading.Thread(target=run_detection_thread)
        detection_thread.daemon = True
        detection_thread.start()
        
        app.logger.info("Detection started successfully")  # Debug log
        return jsonify({"status": "started", "session_id": current_session.session_id})
    
    except Exception as e:
        app.logger.error(f"Error starting detection: {str(e)}")  # Debug log
        return jsonify({"status": "error", "message": str(e)})

@app.route('/stop_detection')
def stop_detection():
    global is_running, cap, current_session
    
    app.logger.info("Stop detection endpoint called")  # Debug log
    
    if not is_running:
        app.logger.info("Detection not running")  # Debug log
        return jsonify({"status": "not_running"})
    
    try:
        is_running = False
        
        # Stop and save the current session
        if current_session:
            current_session.stop()
        
        # Wait for thread to finish
        if detection_thread is not None and detection_thread.is_alive():
            detection_thread.join(timeout=1.0)
        
        # Release camera
        if cap is not None:
            cap.release()
            cap = None
        
        app.logger.info("Detection stopped successfully")  # Debug log
        return jsonify({"status": "stopped"})
    
    except Exception as e:
        app.logger.error(f"Error stopping detection: {str(e)}")  # Debug log
        return jsonify({"status": "error", "message": str(e)})
    
    
@app.route('/sessions')
def list_sessions():
    if not os.path.exists(SESSIONS_DIR):
        return jsonify([])
    
    sessions = []
    for filename in os.listdir(SESSIONS_DIR):
        if filename.endswith('.json'):
            filepath = os.path.join(SESSIONS_DIR, filename)
            with open(filepath, 'r') as f:
                session_data = json.load(f)
                sessions.append({
                    'session_id': session_data['session_id'],
                    'start_time': session_data['start_time'],
                    'frame_count': len(session_data['frames'])
                })
    
    return jsonify(sorted(sessions, key=lambda x: x['start_time'], reverse=True))

@app.route('/sessions/<session_id>')
def get_session(session_id):
    filepath = os.path.join(SESSIONS_DIR, f'session_{session_id}.json')
    if not os.path.exists(filepath):
        return jsonify({"error": "Session not found"}), 404
    
    with open(filepath, 'r') as f:
        return jsonify(json.load(f))
    
@app.route('/status')
def get_status():
    return jsonify(detection_status)

@app.route('/logs')
def get_logs():
    return jsonify(logs)

@app.route('/set_threshold/<int:threshold>')
def set_threshold(threshold):
    global frame_check_threshold
    
    if threshold < 5:
        threshold = 5
    elif threshold > 50:
        threshold = 50
    
    frame_check_threshold = threshold
    add_to_log(f"Drowsiness threshold set to {threshold}")
    return jsonify({"status": "success", "threshold": threshold})

@app.route('/api/profiles', methods=['GET'])
def get_profiles():
    try:
        if PROFILES_FILE.exists():
            with open(PROFILES_FILE, 'r') as f:
                return jsonify(json.load(f))
        return jsonify({})
    except Exception as e:
        app.logger.error(f"Error loading profiles: {str(e)}")
        return jsonify({"error": "Failed to load profiles"}), 500

@app.route('/api/profiles', methods=['POST'])
def save_profiles():
    try:
        profiles = request.json
        with open(PROFILES_FILE, 'w') as f:
            json.dump(profiles, f, indent=2)
        return jsonify({"status": "success"})
    except Exception as e:
        app.logger.error(f"Error saving profiles: {str(e)}")
        return jsonify({"error": "Failed to save profiles"}), 500

if __name__ == '__main__':
    # Make sure model directory exists
    os.makedirs('model', exist_ok=True)
    
    # Load the model on startup
    load_detection_model()
    
    # Run the application
    app.run(debug=True, threaded=True)
# Driver Drowsiness Detection Model

Made by Vidhi Sunil Bajaj, Kanak Parmar Rajput and Shanu Patel
Introduction to Deep Learning - Mini Project

A real-time system that watches the driver through a webcam and raises an
alert when the eyes stay closed too long. It combines MediaPipe Face Mesh,
the Eye Aspect Ratio (EAR) with automatic per-user calibration, and a CNN
eye classifier, and shows everything on a Flask web dashboard.

## Features
- Live webcam detection with open / closed eye status
- Works with or without glasses and in dim light (EAR + CLAHE + CNN fallback)
- Automatic calibration to each user's eye size
- Dashboard: live video, drowsiness level, charts, system logs, alert banner and sound
- Adjustable alert sensitivity, dark and light themes

## Setup
Requires Python 3.10.

    python -m venv venv
    venv\Scripts\activate
    pip install -r requirements.txt
    python app.py

Open http://127.0.0.1:5000, click Start Detection and keep your eyes open
for about 3 seconds while it calibrates.

## Project structure
    app.py                Flask server and detection pipeline
    templates/index.html  Dashboard
    static/sounds/        Alert sounds
    model/                Trained CNN (drowsiness_model.keras)
    notebooks/            Model training notebook
    split_dataset.py      80/20 train-test split script
    docs/                 Project report

## Credits
Based on https://github.com/SUY18ASH/driver-drowsiness-detection by
Suyash Chouksey and Srajan Soni (MIT licensed). Our changes: hybrid EAR + CNN
detection with calibration, dim-light and glasses handling, a redesigned
dashboard, and dependency and model-loading fixes.

## License
MIT. See LICENSE.
# M5Stack Game Pose API

Python HTTP service for recognizing three game poses from a laptop camera or an image supplied by another application.

## Run

```powershell
cd m5stack_imu
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r pose_api\requirements.txt
python -m uvicorn pose_api.app:app --host 127.0.0.1 --port 8000
```

The API uses the existing `edge\yolov8n-pose.pt` weights and the edge detector's 0.5 person confidence and 0.45 keypoint confidence thresholds. Set `YOLO_MODEL` to a different local model path to override them.

Open the local game at `http://127.0.0.1:8000/game/`. Serve it from this API origin so the camera endpoints and browser Bluetooth/Serial APIs are available to the page.

## HTTP API

- `GET /health` — service health.
- `POST /api/pose/predict` — multipart image upload, field name `file`, max 10 MB.
- `POST /api/camera/start` — start laptop camera; optional JSON body `{"device": 0}`.
- `POST /api/camera/stop` — stop camera capture.
- `GET /api/camera/status` — camera running state, latest result, and camera error.
- `GET /api/pose/latest` — latest camera result; returns HTTP 409 before the first result.

Example image request:

```powershell
curl.exe -F "file=@pose.jpg" http://127.0.0.1:8000/api/pose/predict
```

Example response:

```json
{
  "pose": "hands_up",
  "pose_label": "雙手舉高",
  "confidence": 0.9,
  "person_detected": true,
  "model": "C:\\path\\to\\m5stack_imu\\edge\\yolov8n-pose.pt",
  "timestamp": "2026-12-11T07:00:00+00:00"
}
```

`pose` is one of `hands_up`, `arms_crossed`, `arm_extended`, or `unknown`. The `arm_extended` value is retained for API compatibility; its displayed label is `單手平舉`, detected when one arm is straight and approximately horizontal in the image. A client can map these stable values to its own game skills. Invalid images return HTTP 400, an unavailable camera returns 503, and model loading/inference errors are reported as HTTP 503.

The webcam is configured for a 30 FPS capture target, while pose inference samples the newest frame once per second. `/api/camera/status` reports the target, one-second inference interval, device-reported FPS, and measured capture FPS; the actual capture rate depends on camera support and hardware. A held pose is reported only when it changes, so it does not repeatedly trigger while held. Preview runs in a window titled `M5Stack Game - Pose Recognition`; press `q` while the preview is focused, or call the stop endpoint, to stop it.

The live preview always displays the newest camera frame with the latest action label, avoiding the delay caused by showing a previously inferred frame. Its 2D keypoint rules classify hands raised, crossed forearms at chest level using the `edge/enviroment_pose.py` rule, or exactly one straight arm held approximately horizontal. A regular webcam cannot reliably prove that the hand is moving toward the camera; accurate depth/direction detection needs a calibrated 3D pose model or depth camera.

The game maps hands-up to Fireball, crossed arms to Thunder, and one arm held level to Wind Cut. M5Stack swing events use `light`/`medium`/`strong` tiers, which consume 1/2/5 stamina points. The game regenerates one stamina point per second.

The service binds to localhost by default and has no authentication. Do not expose it directly to an untrusted network.

## Test

```powershell
python -m unittest discover -s pose_api\tests -v
```

## 在 Windows CMD 測試並查看動作

開啟第一個 CMD 視窗，進入 `m5stack_imu` 目錄並啟動服務：

```bat
cd /d C:\Users\ninja\Documents\M5stack-game\m5stack_imu
py -m pip uninstall opencv-python-headless -y
py -m pip install -r pose_api\requirements.txt
py -m uvicorn pose_api.app:app --host 127.0.0.1 --port 8000
```

此服務需要可開啟視窗的 `opencv-python`；若之前安裝過 `opencv-python-headless`，請先移除（如上方指令）。姿勢模型會直接使用專案 `edge` 資料夾內的權重，不需另外下載。接著另開第二個 CMD 視窗，啟動筆電攝影機：

```bat
curl.exe -X POST http://127.0.0.1:8000/api/camera/start
```

啟動後會開啟攝影機預覽視窗；在第一個 CMD 視窗做三種姿勢。每次辨識結果改變時，服務會印出動作名稱，例如 `[姿勢辨識] 單手平舉 (arm_extended, 信心度 0.91)`。保持同一姿勢不會重複輸出，避免每一幀都刷屏。預覽視窗按 `q` 可停止攝影機；第二個 CMD 也可讀取目前結果或停止攝影機：

```bat
curl.exe http://127.0.0.1:8000/api/pose/latest
curl.exe -X POST http://127.0.0.1:8000/api/camera/stop
```

也可以用照片測試，不需啟動攝影機；將 `pose.jpg` 換成照片路徑，JSON 結果和辨識動作會分別顯示在第二個和第一個 CMD：

```bat
curl.exe -F "file=@C:\path\to\pose.jpg" http://127.0.0.1:8000/api/pose/predict
```

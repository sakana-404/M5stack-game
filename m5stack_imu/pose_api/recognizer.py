from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from ultralytics import YOLO

from .pose_classifier import classify_pose

logger = logging.getLogger(__name__)

POSE_LABELS = {
    "hands_up": "雙手舉高",
    "arms_crossed": "雙手交叉放胸前",
    "arm_extended": "單手平舉",
    "unknown": "未辨識",
}
EDGE_MODEL_PATH = Path(__file__).resolve().parent.parent / "edge" / "yolov8n-pose.pt"


class InferenceError(RuntimeError):
    pass


class PoseRecognizer:
    def __init__(self, model_name: str | None = None) -> None:
        self.model_name = model_name or os.getenv("YOLO_MODEL", str(EDGE_MODEL_PATH))
        self._model: YOLO | None = None
        self._lock = threading.Lock()
        self._last_logged_pose: str | None = None

    def _report_pose_change(self, pose: str, confidence: float) -> None:
        if pose == self._last_logged_pose:
            return
        self._last_logged_pose = pose
        print(
            f"[姿勢辨識] {POSE_LABELS[pose]} ({pose}, 信心度 {confidence:.2f})",
            flush=True,
        )

    def _load_model(self) -> YOLO:
        if self._model is None:
            try:
                self._model = YOLO(self.model_name)
            except Exception as exc:
                logger.exception("Could not load YOLO pose model %s", self.model_name)
                raise InferenceError(f"無法載入 YOLO 模型 {self.model_name}：{exc}") from exc
        return self._model

    def predict(self, image: np.ndarray) -> dict[str, Any]:
        with self._lock:
            try:
                result = self._load_model().predict(
                    image,
                    conf=0.5,
                    imgsz=640,
                    verbose=False,
                )[0]
                keypoints = result.keypoints.data if result.keypoints is not None else None
                if keypoints is None or len(keypoints) == 0:
                    pose, confidence = "unknown", 0.0
                    person_detected = False
                else:
                    people = keypoints.cpu().numpy()
                    boxes = result.boxes
                    if boxes is not None and boxes.conf is not None and len(boxes.conf) == len(people):
                        person_index = int(boxes.conf.argmax().item())
                    else:
                        person_index = 0
                    pose, confidence = classify_pose(people[person_index])
                    person_detected = True
                self._report_pose_change(pose, confidence)
            except InferenceError:
                raise
            except Exception as exc:
                logger.exception("YOLO pose inference failed")
                raise InferenceError(f"YOLO 姿勢推論失敗：{exc}") from exc

        response = {
            "pose": pose,
            "pose_label": POSE_LABELS[pose],
            "confidence": confidence,
            "person_detected": person_detected,
            "model": self.model_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        return response

    def predict_image_bytes(self, content: bytes) -> dict[str, Any]:
        encoded = np.frombuffer(content, dtype=np.uint8)
        image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("檔案不是有效的影像")
        return self.predict(image)

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import cv2
import numpy as np

from .recognizer import InferenceError, PoseRecognizer

logger = logging.getLogger(__name__)

TARGET_FPS = 30
INFERENCE_INTERVAL_SECONDS = 1.0
WINDOW_NAME = "M5Stack Game - Pose Recognition"


class CameraManager:
    def __init__(self, recognizer: PoseRecognizer) -> None:
        self._recognizer = recognizer
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._capture: cv2.VideoCapture | None = None
        self._capture_thread: threading.Thread | None = None
        self._inference_thread: threading.Thread | None = None
        self._frame: np.ndarray | None = None
        self._frame_sequence = 0
        self._latest: dict[str, Any] | None = None
        self._error: str | None = None
        self._capture_fps = 0.0
        self._device_fps = 0.0

    def start(self, device: int = 0) -> dict[str, Any]:
        with self._lock:
            if any(
                thread is not None and thread.is_alive()
                for thread in (self._capture_thread, self._inference_thread)
            ):
                raise RuntimeError("筆電攝影機已在執行")
            capture = cv2.VideoCapture(device)
            if not capture.isOpened():
                capture.release()
                raise OSError(f"無法開啟攝影機裝置 {device}")

            capture.set(cv2.CAP_PROP_FPS, TARGET_FPS)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            ok, first_frame = capture.read()
            if not ok:
                capture.release()
                raise OSError(f"攝影機裝置 {device} 無法讀取影像")

            self._capture = capture
            self._frame = first_frame
            self._frame_sequence = 1
            self._latest = None
            self._error = None
            self._capture_fps = 0.0
            self._device_fps = round(capture.get(cv2.CAP_PROP_FPS), 1)
            self._stop_event.clear()
            self._inference_thread = threading.Thread(
                target=self._run_inference, name="pose-inference", daemon=True
            )
            self._capture_thread = threading.Thread(
                target=self._run_capture, name="pose-camera", daemon=True
            )
            self._inference_thread.start()
            self._capture_thread.start()
        return self.status()

    def _run_capture(self) -> None:
        capture = self._capture
        if capture is None:
            return

        interval = 1 / TARGET_FPS
        next_frame_at = time.monotonic()
        fps_started_at = next_frame_at
        frames_since_update = 0
        try:
            cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
            while not self._stop_event.is_set():
                ok, frame = capture.read()
                if not ok:
                    self._error = "攝影機影像讀取失敗"
                    break

                with self._lock:
                    self._frame = frame
                    self._frame_sequence += 1
                    result = dict(self._latest) if self._latest is not None else None

                display = frame.copy()
                if result is not None:
                    text = f"{result['pose_label']} ({result['confidence']:.2f})"
                    cv2.putText(
                        display, text, (20, 40), cv2.FONT_HERSHEY_SIMPLEX,
                        0.9, (0, 255, 0), 2, cv2.LINE_AA,
                    )
                cv2.imshow(WINDOW_NAME, display)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    self._stop_event.set()
                    break

                frames_since_update += 1
                now = time.monotonic()
                elapsed = now - fps_started_at
                if elapsed >= 1:
                    with self._lock:
                        self._capture_fps = round(frames_since_update / elapsed, 1)
                    fps_started_at = now
                    frames_since_update = 0

                next_frame_at += interval
                delay = next_frame_at - time.monotonic()
                if delay > 0:
                    self._stop_event.wait(delay)
                else:
                    next_frame_at = time.monotonic()
        except Exception as exc:
            logger.exception("Camera capture or preview failed")
            self._error = f"攝影機擷取或預覽失敗：{exc}"
        finally:
            self._stop_event.set()
            try:
                capture.release()
            except Exception:
                logger.exception("Could not release camera capture")
            try:
                cv2.destroyWindow(WINDOW_NAME)
            except cv2.error:
                logger.debug("Camera preview window was not created")
            finally:
                with self._lock:
                    if self._capture is capture:
                        self._capture = None

    def _run_inference(self) -> None:
        last_sequence = 0
        next_inference_at = time.monotonic()
        while not self._stop_event.is_set():
            delay = next_inference_at - time.monotonic()
            if delay > 0 and self._stop_event.wait(delay):
                break
            with self._lock:
                frame = self._frame.copy() if self._frame is not None else None
                sequence = self._frame_sequence
            if frame is None or sequence == last_sequence:
                next_inference_at = time.monotonic() + INFERENCE_INTERVAL_SECONDS
                continue
            last_sequence = sequence
            try:
                result = self._recognizer.predict(frame)
            except InferenceError as exc:
                self._error = str(exc)
                self._stop_event.set()
                break
            except Exception as exc:
                logger.exception("Pose inference failed")
                self._error = f"姿勢辨識失敗：{exc}"
                self._stop_event.set()
                break
            with self._lock:
                self._latest = result
            next_inference_at += INFERENCE_INTERVAL_SECONDS
            now = time.monotonic()
            if next_inference_at <= now:
                next_inference_at = now + INFERENCE_INTERVAL_SECONDS

    def stop(self) -> dict[str, Any]:
        with self._lock:
            threads = [self._capture_thread, self._inference_thread]
            active_threads = [thread for thread in threads if thread is not None and thread.is_alive()]
            if active_threads:
                self._stop_event.set()
        if not active_threads:
            with self._lock:
                self._capture_thread = None
                self._inference_thread = None
            return self.status()

        for thread in active_threads:
            thread.join(timeout=5)
        if any(thread.is_alive() for thread in active_threads):
            raise TimeoutError("攝影機或辨識執行緒尚未停止")
        with self._lock:
            self._capture_thread = None
            self._inference_thread = None
        return self.status()

    def latest(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._latest) if self._latest is not None else None

    def status(self) -> dict[str, Any]:
        with self._lock:
            capture_thread = self._capture_thread
            return {
                "running": bool(
                    capture_thread and capture_thread.is_alive() and not self._stop_event.is_set()
                ),
                "target_fps": TARGET_FPS,
                "inference_interval_seconds": INFERENCE_INTERVAL_SECONDS,
                "device_fps": self._device_fps,
                "capture_fps": self._capture_fps,
                "latest": dict(self._latest) if self._latest is not None else None,
                "error": self._error,
            }

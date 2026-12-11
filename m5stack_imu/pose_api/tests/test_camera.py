import unittest
from unittest.mock import patch

import cv2
import numpy as np

from pose_api.camera import CameraManager


class FakeCapture:
    def __init__(self) -> None:
        self.frame = np.zeros((64, 64, 3), dtype=np.uint8)
        self.set_calls: list[tuple[int, float]] = []
        self.released = False

    def isOpened(self) -> bool:
        return True

    def set(self, property_id: int, value: float) -> bool:
        self.set_calls.append((property_id, value))
        return True

    def get(self, property_id: int) -> float:
        return 30.0

    def read(self) -> tuple[bool, np.ndarray]:
        return True, self.frame.copy()

    def release(self) -> None:
        self.released = True


class FakeRecognizer:
    def predict(self, frame: np.ndarray) -> dict:
        return {
            "pose": "hands_up",
            "pose_label": "雙手舉高",
            "confidence": 0.9,
        }


class CameraManagerTests(unittest.TestCase):
    def test_requests_30_fps_and_displays_preview_window(self) -> None:
        capture = FakeCapture()
        with (
            patch("pose_api.camera.cv2.VideoCapture", return_value=capture),
            patch("pose_api.camera.cv2.namedWindow") as named_window,
            patch("pose_api.camera.cv2.imshow") as show_image,
            patch("pose_api.camera.cv2.waitKey", return_value=ord("q")),
            patch("pose_api.camera.cv2.destroyWindow"),
        ):
            manager = CameraManager(FakeRecognizer())
            manager.start()
            status = manager.stop()

        self.assertIn((cv2.CAP_PROP_FPS, 30), capture.set_calls)
        self.assertIn((cv2.CAP_PROP_BUFFERSIZE, 1), capture.set_calls)
        named_window.assert_called_once()
        show_image.assert_called()
        self.assertEqual(status["target_fps"], 30)
        self.assertEqual(status["inference_interval_seconds"], 1.0)
        self.assertTrue(capture.released)


if __name__ == "__main__":
    unittest.main()

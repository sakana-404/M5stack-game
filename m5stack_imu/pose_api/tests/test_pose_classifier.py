import unittest

import numpy as np

from pose_api.pose_classifier import classify_pose


def make_keypoints() -> np.ndarray:
    points = np.zeros((17, 3), dtype=float)
    points[:, 2] = 0.9
    points[5] = [40, 40, 0.9]
    points[6] = [60, 40, 0.9]
    points[7] = [35, 55, 0.9]
    points[8] = [65, 55, 0.9]
    points[9] = [30, 70, 0.9]
    points[10] = [70, 70, 0.9]
    points[11] = [43, 90, 0.9]
    points[12] = [57, 90, 0.9]
    return points


class PoseClassifierTests(unittest.TestCase):
    def test_detects_both_hands_raised(self) -> None:
        points = make_keypoints()
        points[9, 1] = 20
        points[10, 1] = 20
        self.assertEqual(classify_pose(points)[0], "hands_up")

    def test_detects_crossed_arms_at_chest(self) -> None:
        points = make_keypoints()
        points[7] = [45, 70, 0.9]
        points[8] = [55, 70, 0.9]
        points[9] = [56, 55, 0.9]
        points[10] = [44, 55, 0.9]
        self.assertEqual(classify_pose(points)[0], "arms_crossed")

    def test_crossed_arms_use_edge_keypoint_confidence_threshold(self) -> None:
        points = make_keypoints()
        points[7] = [45, 70, 0.3]
        points[8] = [55, 70, 0.3]
        points[9] = [56, 55, 0.3]
        points[10] = [44, 55, 0.3]
        self.assertEqual(classify_pose(points)[0], "arms_crossed")

    def test_detects_one_straight_arm_held_out_horizontally(self) -> None:
        points = make_keypoints()
        points[7] = [30, 40, 0.9]
        points[9] = [20, 40, 0.9]
        self.assertEqual(classify_pose(points)[0], "arm_extended")

    def test_does_not_classify_a_vertical_arm_as_held_out(self) -> None:
        points = make_keypoints()
        points[7] = [40, 50, 0.9]
        points[9] = [40, 60, 0.9]
        self.assertEqual(classify_pose(points)[0], "unknown")

    def test_rejects_missing_or_low_confidence_keypoints(self) -> None:
        self.assertEqual(classify_pose([]), ("unknown", 0.0))
        points = make_keypoints()
        points[9, 2] = 0.1
        self.assertEqual(classify_pose(points), ("unknown", 0.0))


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import math
from typing import Any

import numpy as np

KEYPOINT_CONFIDENCE = 0.45
CROSS_KEYPOINT_CONFIDENCE = 0.25
LEFT_SHOULDER, RIGHT_SHOULDER = 5, 6
LEFT_ELBOW, RIGHT_ELBOW = 7, 8
LEFT_WRIST, RIGHT_WRIST = 9, 10
LEFT_HIP, RIGHT_HIP = 11, 12


def _distance(first: np.ndarray, second: np.ndarray) -> float:
    return float(np.linalg.norm(first[:2] - second[:2]))


def _is_chest_crossed(points: np.ndarray) -> tuple[bool, float]:
    required = (LEFT_SHOULDER, RIGHT_SHOULDER, LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST, RIGHT_WRIST)

    def visible(index: int) -> bool:
        return bool(
            np.isfinite(points[index, :3]).all()
            and points[index, 2] >= CROSS_KEYPOINT_CONFIDENCE
            and not np.all(points[index, :2] == 0)
        )

    if not all(visible(index) for index in required):
        return False, 0.0

    left_shoulder, right_shoulder, left_elbow, right_elbow, left_wrist, right_wrist = (
        points[index, :2] for index in required
    )
    scale = _distance(left_shoulder, right_shoulder)
    if scale < 1e-5:
        return False, 0.0

    side_facing_camera = False
    if all(
        visible(index) for index in (LEFT_HIP, RIGHT_HIP, 1, 2)
    ):
        torso_height = max(
            0.0,
            (points[LEFT_HIP, 1] + points[RIGHT_HIP, 1]
             - left_shoulder[1] - right_shoulder[1]) / 2,
        )
        side_facing_camera = torso_height > 1.5 * scale
        if side_facing_camera:
            scale = max(scale, min(0.8 * torso_height, 1.4 * scale))

    left_forearm_length = _distance(left_wrist, left_elbow)
    right_forearm_length = _distance(right_wrist, right_elbow)
    minimum_forearm = (0.1 if side_facing_camera else 0.2) * scale
    if min(left_forearm_length, right_forearm_length) < minimum_forearm:
        return False, 0.0

    left_forearm = left_wrist - left_elbow
    right_forearm = right_wrist - right_elbow
    sine = abs(
        left_forearm[0] * right_forearm[1]
        - left_forearm[1] * right_forearm[0]
    ) / (left_forearm_length * right_forearm_length)

    def cross(first: np.ndarray, second: np.ndarray, point: np.ndarray) -> float:
        vector = second - first
        offset = point - first
        return float(vector[0] * offset[1] - vector[1] * offset[0])

    segments_intersect = (
        cross(left_elbow, left_wrist, right_elbow)
        * cross(left_elbow, left_wrist, right_wrist) <= 0
        and cross(right_elbow, right_wrist, left_elbow)
        * cross(right_elbow, right_wrist, left_wrist) <= 0
    )

    def point_segment_distance(
        point: np.ndarray, start: np.ndarray, end: np.ndarray
    ) -> float:
        vector = end - start
        ratio = float(np.dot(point - start, vector) / (np.dot(vector, vector) + 1e-9))
        closest = start + np.clip(ratio, 0, 1) * vector
        return float(np.linalg.norm(point - closest))

    gap = min(
        point_segment_distance(right_elbow, left_elbow, left_wrist),
        point_segment_distance(right_wrist, left_elbow, left_wrist),
        point_segment_distance(left_elbow, right_elbow, right_wrist),
        point_segment_distance(left_wrist, right_elbow, right_wrist),
    )
    crossed = (
        sine > (0.12 if side_facing_camera else 0.25)
        and (segments_intersect or gap < (0.28 if side_facing_camera else 0.18) * scale)
    )
    shoulder_y = (left_shoulder[1] + right_shoulder[1]) / 2
    chest_height = (
        left_wrist[1] < left_elbow[1]
        and right_wrist[1] < right_elbow[1]
        and shoulder_y - 0.35 * scale < min(left_wrist[1], right_wrist[1])
        and max(left_wrist[1], right_wrist[1]) < shoulder_y + 1.15 * scale
        and min(left_elbow[1], right_elbow[1]) > shoulder_y - 0.1 * scale
    )
    confidence = min(float(points[index, 2]) for index in required)
    return crossed and chest_height, confidence


def classify_pose(keypoints: Any) -> tuple[str, float]:
    """Classify COCO-17 YOLO pose keypoints using edge-detector body geometry."""
    points = np.asarray(keypoints, dtype=float)
    if points.ndim != 2 or points.shape[0] < 17 or points.shape[1] < 3:
        return "unknown", 0.0

    def visible(index: int) -> bool:
        return bool(np.isfinite(points[index, :3]).all() and points[index, 2] >= KEYPOINT_CONFIDENCE)

    chest_crossed, chest_confidence = _is_chest_crossed(points)
    if chest_crossed:
        return "arms_crossed", round(chest_confidence, 3)

    if not all(visible(index) for index in (LEFT_SHOULDER, RIGHT_SHOULDER, LEFT_WRIST, RIGHT_WRIST)):
        return "unknown", 0.0

    left_shoulder = points[LEFT_SHOULDER, :2]
    right_shoulder = points[RIGHT_SHOULDER, :2]
    left_wrist = points[LEFT_WRIST, :2]
    right_wrist = points[RIGHT_WRIST, :2]
    shoulder_center = (left_shoulder + right_shoulder) / 2
    shoulder_width = _distance(left_shoulder, right_shoulder)
    if shoulder_width < 1:
        return "unknown", 0.0

    shoulder_confidence = min(points[LEFT_SHOULDER, 2], points[RIGHT_SHOULDER, 2])
    wrist_confidence = min(points[LEFT_WRIST, 2], points[RIGHT_WRIST, 2])

    if (
        left_wrist[1] < left_shoulder[1] - shoulder_width * 0.1
        and right_wrist[1] < right_shoulder[1] - shoulder_width * 0.1
    ):
        return "hands_up", round(float(min(shoulder_confidence, wrist_confidence)), 3)

    def arm_is_level(shoulder_index: int, elbow_index: int, wrist_index: int) -> bool:
        if not all(visible(index) for index in (shoulder_index, elbow_index, wrist_index)):
            return False
        shoulder = points[shoulder_index, :2]
        elbow = points[elbow_index, :2]
        wrist = points[wrist_index, :2]
        upper_arm = shoulder - elbow
        forearm = wrist - elbow
        length_product = float(np.linalg.norm(upper_arm) * np.linalg.norm(forearm))
        if length_product == 0:
            return False
        angle_cosine = float(np.dot(upper_arm, forearm) / length_product)
        angle_degrees = math.degrees(math.acos(max(-1.0, min(1.0, angle_cosine))))
        arm_length = _distance(shoulder, wrist)
        horizontal = abs(float(wrist[0] - shoulder[0])) >= arm_length * math.cos(math.radians(25))
        level_with_shoulder = abs(float(wrist[1] - shoulder[1])) <= arm_length * math.sin(math.radians(25))
        return angle_degrees >= 150 and arm_length >= shoulder_width * 0.75 and horizontal and level_with_shoulder

    left_level = arm_is_level(LEFT_SHOULDER, LEFT_ELBOW, LEFT_WRIST)
    right_level = arm_is_level(RIGHT_SHOULDER, RIGHT_ELBOW, RIGHT_WRIST)
    if left_level != right_level:
        side = (LEFT_SHOULDER, LEFT_ELBOW, LEFT_WRIST) if left_level else (
            RIGHT_SHOULDER, RIGHT_ELBOW, RIGHT_WRIST
        )
        return "arm_extended", round(min(float(points[index, 2]) for index in side), 3)

    return "unknown", 0.0

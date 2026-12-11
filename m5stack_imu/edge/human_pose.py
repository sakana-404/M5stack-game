# 人員異常手勢偵測與主機通報。

"""使用 YOLOv8n-pose 分析攝影機、影片或圖片中的人體姿勢。"""

from __future__ import annotations

# 標準函式庫：解析命令列參數與產生告警時間。
import argparse
import json
import time

# 第三方套件：OpenCV 負責畫面顯示，NumPy 負責座標運算，YOLO 負責姿勢偵測。
import cv2
import numpy as np
from ultralytics import YOLO

from sender import EdgeSender


# YOLOv8-pose 採用的 COCO 人體關鍵點索引。
NOSE, LEFT_EAR, RIGHT_EAR = 0, 3, 4
LEFT_SHOULDER, RIGHT_SHOULDER = 5, 6
LEFT_ELBOW, RIGHT_ELBOW = 7, 8
LEFT_WRIST, RIGHT_WRIST = 9, 10
LEFT_HIP, RIGHT_HIP = 11, 12


def parse_source(value: str) -> int | str:
    """整數字串視為攝影機編號，其餘內容保留為檔案路徑或串流網址。"""
    try:
        return int(value)
    except ValueError:
        return value


def build_parser() -> argparse.ArgumentParser:
    """建立並回傳程式所需的命令列參數解析器。"""

    parser = argparse.ArgumentParser(description=__doc__)
    # 輸入來源與模型設定。
    parser.add_argument(
        "--source",
        default="0",
        help="Camera index, video/image path, or stream URL (default: 0)",
    )
    parser.add_argument(
        "--model",
        default="yolov8n-pose.pt",
        help="YOLO pose weights (default: yolov8n-pose.pt)",
    )
    # 偵測信心門檻與求助姿勢需持續的影格數。
    parser.add_argument("--confidence", type=float, default=0.5)
    parser.add_argument(
        "--keypoint-confidence",
        type=float,
        default=0.45,
        help="Minimum confidence for keypoints used by the gesture rule",
    )
    parser.add_argument(
        "--hold-frames",
        type=int,
        default=1,
        help="Consecutive matching frames required before reporting an alert",
    )
    # 執行裝置與輸出檔案選項。
    parser.add_argument("--device", default=None, help="For example: cpu, 0, or 0,1")
    parser.add_argument("--save", action="store_true", help="Save annotated output to runs/")
    return parser


def is_distress_gesture(
    points: np.ndarray,
    confidences: np.ndarray,
    min_confidence: float,
    diagnostics: list[str] | None = None,
) -> bool:
    """判斷是否單手伸直朝上，或一手放胸前且另一手舉高。"""
    if confidences is None or np.any(
        confidences[[LEFT_SHOULDER, RIGHT_SHOULDER]] < min_confidence
    ):
        if diagnostics is not None:
            diagnostics.append("Shoulder confidence too low")
        return False

    left_shoulder = points[LEFT_SHOULDER]
    right_shoulder = points[RIGHT_SHOULDER]
    shoulder_center = (left_shoulder + right_shoulder) / 2
    shoulder_width = float(np.linalg.norm(left_shoulder - right_shoulder))
    if shoulder_width < 10:
        if diagnostics is not None:
            diagnostics.append("Shoulder width below 10 px")
        return False

    hips_visible = (
        confidences[LEFT_HIP] >= min_confidence
        and confidences[RIGHT_HIP] >= min_confidence
    )
    if hips_visible:
        hip_center = (points[LEFT_HIP] + points[RIGHT_HIP]) / 2
        torso_vector = hip_center - shoulder_center
    else:
        torso_vector = np.array([0.0, 1.6 * shoulder_width])

    torso_height = float(np.linalg.norm(torso_vector))
    if torso_height < 0.5 * shoulder_width or torso_vector[1] <= 0:
        torso_height = 1.6 * shoulder_width
        torso_vector = np.array([0.0, torso_height])
    torso_down = torso_vector / torso_height
    torso_across = np.array([torso_down[1], -torso_down[0]])
    chest_depth = min(0.30 * torso_height, 0.65 * shoulder_width)
    chest_center = shoulder_center + chest_depth * torso_down
    chest_radius_x = 0.48 * shoulder_width
    chest_radius_y = min(0.40 * shoulder_width, 0.24 * torso_height)

    def at_chest(wrist_index: int, elbow_index: int, shoulder_index: int) -> bool:
        if np.any(confidences[[wrist_index, elbow_index]] < min_confidence):
            return False
        wrist = points[wrist_index]
        offset = wrist - chest_center
        across = np.dot(offset, torso_across) / chest_radius_x
        down = np.dot(offset, torso_down) / chest_radius_y
        shoulder_side = np.sign(
            np.dot(points[shoulder_index] - shoulder_center, torso_across)
        )
        inward_reach = shoulder_side * np.dot(
            points[elbow_index] - wrist, torso_across
        )
        return across**2 + down**2 <= 1.0 and inward_reach >= 0.12 * shoulder_width

    def raised(
        wrist_index: int, elbow_index: int, shoulder_index: int, ear_index: int | None
    ) -> bool:
        if confidences[wrist_index] < min_confidence:
            return False
        wrist = points[wrist_index]
        shoulder = points[shoulder_index]
        vertical_rise = shoulder[1] - wrist[1]
        horizontal_reach = abs(wrist[0] - shoulder[0])

        if ear_index is not None and vertical_rise > 0:
            other_ear = RIGHT_EAR if ear_index == LEFT_EAR else LEFT_EAR
            ear = None
            if confidences[ear_index] >= min_confidence:
                ear = points[ear_index]
            elif confidences[NOSE] >= min_confidence:
                side = np.sign(np.dot(shoulder - shoulder_center, torso_across))
                ear = points[NOSE] + side * (0.20 * shoulder_width) * torso_across
            elif confidences[other_ear] >= min_confidence:
                head_along_torso = np.dot(points[other_ear] - shoulder, torso_down)
                ear = shoulder + head_along_torso * torso_down

            if ear is not None:
                if np.linalg.norm(wrist - ear) <= 0.35 * shoulder_width:
                    return True
                if confidences[elbow_index] >= min_confidence:
                    forearm = wrist - points[elbow_index]
                    length = np.linalg.norm(forearm)
                    if length > 0:
                        direction = forearm / length
                        palm_reach = np.clip(
                            np.dot(ear - wrist, direction), 0, 0.25 * shoulder_width
                        )
                        palm = wrist + palm_reach * direction
                        if np.linalg.norm(palm - ear) <= 0.25 * shoulder_width:
                            return True

        max_horizontal_ratio = np.tan(np.deg2rad(20)) if ear_index is None else 1.0
        if vertical_rise <= 0 or horizontal_reach > vertical_rise * max_horizontal_ratio:
            return False

        if confidences[elbow_index] < min_confidence:
            return False
        elbow = points[elbow_index]
        upper_arm = shoulder - elbow
        forearm = wrist - elbow
        length_product = np.linalg.norm(upper_arm) * np.linalg.norm(forearm)
        return length_product > 0 and np.dot(upper_arm, forearm) <= (
            np.cos(np.deg2rad(165)) * length_product
        )

    left_chest = at_chest(LEFT_WRIST, LEFT_ELBOW, LEFT_SHOULDER)
    right_chest = at_chest(RIGHT_WRIST, RIGHT_ELBOW, RIGHT_SHOULDER)
    left_raised = raised(LEFT_WRIST, LEFT_ELBOW, LEFT_SHOULDER, LEFT_EAR)
    right_raised = raised(RIGHT_WRIST, RIGHT_ELBOW, RIGHT_SHOULDER, RIGHT_EAR)
    left_vertical = raised(LEFT_WRIST, LEFT_ELBOW, LEFT_SHOULDER, None)
    right_vertical = raised(RIGHT_WRIST, RIGHT_ELBOW, RIGHT_SHOULDER, None)
    if diagnostics is not None:
        for side, shoulder, elbow, wrist, chest, up, vertical in (
            ("L", LEFT_SHOULDER, LEFT_ELBOW, LEFT_WRIST, left_chest, left_raised, left_vertical),
            ("R", RIGHT_SHOULDER, RIGHT_ELBOW, RIGHT_WRIST, right_chest, right_raised, right_vertical),
        ):
            dx, dy = points[wrist] - points[shoulder]
            angle = np.degrees(np.arctan2(-dy, abs(dx)))
            elbow_status = "low conf"
            if confidences[elbow] >= min_confidence:
                upper = points[shoulder] - points[elbow]
                lower = points[wrist] - points[elbow]
                cross = upper[0] * lower[1] - upper[1] * lower[0]
                elbow_angle = np.degrees(np.arctan2(abs(cross), np.dot(upper, lower)))
                elbow_status = f"{elbow_angle:.0f} deg"
            diagnostics.append(
                f"{side} raise {'OK' if up else 'NO'} ({angle:.0f} deg), "
                f"elbow {elbow_status}, chest {'OK' if chest else 'NO'}, "
                f"solo {'OK' if vertical else 'NO'}"
            )
    return (
        left_vertical or right_vertical
        or (left_chest and right_raised) or (right_chest and left_raised)
    )


def main(argv=None, sender=None) -> None:
    """載入模型、逐幀判斷姿勢，並將已確認告警傳送至主機。

    Args:
        argv: Optional detector command-line arguments.
        sender: Optional edge sender, primarily for integrated execution and tests.

    Returns:
        None.
    """

    # 解析使用者參數並載入 YOLO 姿勢模型。
    args = build_parser().parse_args(argv)
    if sender is None:
        sender = EdgeSender()
    model = YOLO(args.model)

    # 組合 YOLO 推論參數；使用串流模式可逐幀處理，避免一次載入完整影片。
    prediction_args = {
        "source": parse_source(args.source),
        "conf": args.confidence,
        "stream": True,
        "show": False,
        "save": args.save,
        "verbose": False,
    }
    if args.device is not None:
        prediction_args["device"] = args.device

    # matching_frames 記錄連續符合姿勢的影格數；alert_active 防止同一動作重複通報。
    window_name = "YOLOv8n Pose - press Q or ESC to quit"
    matching_frames = 0
    alert_active = False
    try:
        for result in model.predict(**prediction_args):
            # 先取得 YOLO 已畫上骨架與偵測結果的畫面。
            frame = result.plot()
            gesture_found = False

            if result.keypoints is not None and result.keypoints.conf is not None:
                # 將張量轉成 NumPy 陣列，逐一檢查畫面中的每個人。
                all_points = result.keypoints.xy.cpu().numpy()
                all_confidences = result.keypoints.conf.cpu().numpy()
                boxes = result.boxes.xyxy.cpu().numpy()

                for points, confidences, box in zip(
                    all_points, all_confidences, boxes
                ):
                    if not is_distress_gesture(
                        points, confidences, args.keypoint_confidence
                    ):
                        continue
                    gesture_found = True
                    # 對符合求助姿勢的人加上紅框與異常標籤。
                    x1, y1, x2, _ = box.astype(int)
                    cv2.rectangle(frame, (x1, y1), (x2, int(box[3])), (0, 0, 255), 3)
                    cv2.putText(
                        frame,
                        "PERSON ABNORMAL",
                        (x1, max(30, y1 - 12)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.85,
                        (0, 0, 255),
                        2,
                        cv2.LINE_AA,
                    )

            # 只有連續達到指定影格數才確認告警，以降低單幀誤判。
            matching_frames = matching_frames + 1 if gesture_found else 0
            confirmed = matching_frames >= max(1, args.hold_frames)
            if confirmed and not alert_active:
                details = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 人員異常"
                response = sender.send_human(details)
                print(json.dumps(response, ensure_ascii=False), flush=True)
                alert_active = True
            elif not gesture_found:
                # 動作解除後重設狀態，讓下一次出現時能再次通報。
                alert_active = False

            if confirmed:
                # 已確認告警時，在畫面左上角顯示醒目的提示。
                cv2.putText(
                    frame,
                    "ALERT: PERSON ABNORMAL",
                    (20, 42),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    1.0,
                    (0, 0, 255),
                    3,
                    cv2.LINE_AA,
                )
            cv2.imshow(window_name, frame)

            # 每次等待 1 毫秒讀取鍵盤；按 Q 或 Esc 即結束。
            if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                break
    finally:
        # 無論正常離開或發生例外，都關閉 OpenCV 建立的視窗。
        cv2.destroyAllWindows()


# 只有直接執行此檔案時才啟動主程式，作為模組匯入時不會自動執行。
if __name__ == "__main__":
    main()

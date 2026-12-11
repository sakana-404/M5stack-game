"""Run human SOS and environment gesture detection on one camera stream."""

import json
import time

import cv2
from ultralytics import YOLO

import enviroment_pose as environment
from human_pose import build_parser, is_distress_gesture, parse_source
from sender import EdgeSender


def main(argv=None, sender=None):
    """Run both existing gesture rules against one shared YOLO inference stream.

    Args:
        argv: Optional human detector command-line arguments.
        sender: Optional edge sender, primarily for integrated execution and tests.

    Returns:
        None.

    Raises:
        RuntimeError: When the camera cannot be opened or read.
        ValueError: When an unsupported output option is requested.
    """
    args = build_parser().parse_args(argv)
    if args.save:
        raise ValueError("--save is not supported by the combined detector")
    if args.confidence < 0.3:
        raise ValueError(
            "Combined detection requires --confidence to be at least 0.3."
        )
    if sender is None:
        sender = EdgeSender()

    model = YOLO(args.model)
    capture = cv2.VideoCapture(parse_source(args.source))
    if not capture.isOpened():
        capture.release()
        raise RuntimeError("Cannot open the shared camera/video source.")

    people = environment.PeopleSequences(
        environment.HOLD_SECONDS,
        environment.TIMEOUT_SECONDS,
        environment.COOLDOWN_SECONDS,
    )
    smoother = environment.SkeletonSmoother()
    matching_frames = 0
    human_alert_active = False
    recent_environment_alerts = {}
    human_window = "Human SOS Gesture"
    environment_window = "Environment Gesture"

    prediction_args = {
        "persist": True,
        "tracker": "bytetrack.yaml",
        "conf": 0.3,
        "imgsz": environment.IMAGE_SIZE,
        "verbose": False,
    }
    if args.device is not None:
        prediction_args["device"] = args.device

    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                raise RuntimeError("Cannot read from the shared camera/video source.")

            frame = cv2.flip(frame, 1)
            result = model.track(frame, **prediction_args)[0]
            now = time.monotonic()

            human_display = result.plot()
            gesture_found = False
            if (
                result.keypoints is not None
                and result.keypoints.conf is not None
                and result.boxes is not None
            ):
                all_points = result.keypoints.xy.cpu().numpy()
                all_confidences = result.keypoints.conf.cpu().numpy()
                boxes = result.boxes.xyxy.cpu().numpy()
                box_confidences = result.boxes.conf.cpu().numpy()

                for points, confidences, box, box_confidence in zip(
                    all_points, all_confidences, boxes, box_confidences
                ):
                    if box_confidence < args.confidence:
                        continue
                    if not is_distress_gesture(
                        points, confidences, args.keypoint_confidence
                    ):
                        continue

                    gesture_found = True
                    x1, y1, _, _ = box.astype(int)
                    cv2.rectangle(
                        human_display,
                        (x1, y1),
                        (int(box[2]), int(box[3])),
                        (0, 0, 255),
                        3,
                    )
                    cv2.putText(
                        human_display,
                        "PERSON ABNORMAL",
                        (x1, max(30, y1 - 12)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.85,
                        (0, 0, 255),
                        2,
                        cv2.LINE_AA,
                    )

            matching_frames = matching_frames + 1 if gesture_found else 0
            human_confirmed = matching_frames >= max(1, args.hold_frames)
            if human_confirmed and not human_alert_active:
                details = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 人員異常"
                response = sender.send_human(details)
                print(json.dumps(response, ensure_ascii=False), flush=True)
                human_alert_active = True
            elif not gesture_found:
                human_alert_active = False

            if human_confirmed:
                cv2.putText(
                    human_display,
                    "ALERT: PERSON ABNORMAL",
                    (20, 42),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    1.0,
                    (0, 0, 255),
                    3,
                    cv2.LINE_AA,
                )

            observations = {}
            if (
                result.boxes is not None
                and result.boxes.id is not None
                and result.keypoints is not None
                and result.keypoints.conf is not None
            ):
                identities = result.boxes.id.int().cpu().tolist()
                all_points = result.keypoints.xy.cpu().tolist()
                all_confidences = result.keypoints.conf.cpu().tolist()

                for identity, points, confidences in zip(
                    identities, all_points, all_confidences
                ):
                    points = smoother.update(
                        identity,
                        points,
                        confidences,
                        now,
                        environment.KEYPOINT_CONFIDENCE,
                    )
                    reliable = all(
                        confidences[index] >= environment.KEYPOINT_CONFIDENCE
                        for index in (5, 6, 7, 8, 9, 10)
                    )
                    label, _ = environment.inspect_pose(
                        environment.adapt_keypoints(points, confidences),
                        visibility=environment.KEYPOINT_CONFIDENCE,
                    )
                    observations[identity] = (label, reliable)

            for identity in people.update(observations, now):
                response = sender.send_environment(
                    environment.alert_message(identity)
                )
                print(json.dumps(response, ensure_ascii=False), flush=True)
                recent_environment_alerts[identity] = now + 5

            recent_environment_alerts = {
                identity: until
                for identity, until in recent_environment_alerts.items()
                if until > now
            }

            boxes_only = result.new()
            boxes_only.boxes = result.boxes
            environment_display = boxes_only.plot(labels=False, conf=False)

            cv2.imshow(human_window, human_display)
            cv2.imshow(environment_window, environment_display)
            key = cv2.waitKey(1) & 0xFF
            if (
                key in (ord("q"), 27)
                or cv2.getWindowProperty(human_window, cv2.WND_PROP_VISIBLE) < 1
                or cv2.getWindowProperty(environment_window, cv2.WND_PROP_VISIBLE) < 1
            ):
                break
    finally:
        capture.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()

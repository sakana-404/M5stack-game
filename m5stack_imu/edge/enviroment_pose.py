# 環境異常手勢偵測與主機通報。

# 多人叉叉手勢辨識精簡版（不錄影）
# 安裝：python -m pip install ultralytics opencv-python lap
# 執行：python environment_detector_simple.py；按 Q / Esc 離開。
# 與原版相同：YOLOv8n Pose、ByteTrack、640 輸入及全部手勢/平滑條件。

import json
import os
import time
from collections import deque
from dataclasses import dataclass
from math import exp, hypot
from pathlib import Path
from statistics import median
from types import SimpleNamespace

from sender import EdgeSender

# 基本設定
# 攝影機編號：0 通常是內建或第一台攝影機。
CAMERA = 0
# 每個動作需累積的有效時間；短暫漏判不計入有效時間。
HOLD_SECONDS = 0.25
# 頭上動作確認後，胸前動作也必須在此秒數內確認。
TIMEOUT_SECONDS = 5
# 通報後的冷卻時間，避免同一套動作立刻重複觸發。
COOLDOWN_SECONDS = 2
# 關節信心值門檻，不代表有 25% 的實際辨識準確率。
KEYPOINT_CONFIDENCE = 0.25
# 模型推論尺寸，沿用 640，不強制更改攝影機解析度。
IMAGE_SIZE = 640


# 姿勢判斷：先確認骨架，再分別檢查頭上與胸前叉叉。
def inspect_pose(points, width=1, height=1, visibility=0.25):
    """YOLO points adapted to landmark indices; coordinates may be pixels."""

    # 此處使用轉換後的編號：11/12 肩膀、13/14 手肘、15/16 手腕。
    # 六個點都要可靠；鼻子不是必要條件，避免手臂擋臉時漏判。
    required = (11, 12, 13, 14, 15, 16)

    if not points or any(
        (
            min(points[i].visibility, points[i].presence) < visibility
            or (points[i].x == 0 and points[i].y == 0)
            for i in required
        )
    ):
        return ("NONE", "Arms unclear: keep elbows and wrists visible")

    # 主程式傳入像素座標，因此 width、height 預設為 1，不再縮放。
    p = {i: (points[i].x * width, points[i].y * height) for i in required}

    # l/r 表示左右；s=shoulder 肩、e=elbow 肘、w=wrist 腕。
    # 每個點是 (x, y)：往右 x 增加，往下 y 增加；越高的點 y 越小。
    ls, rs, le, re, lw, rw = (p[i] for i in required)

    # 側身時畫面中的肩寬會縮小；可靠的髖部可提供軀幹高度作為補充。
    # 放大上限避免髖部位置誤差使容許範圍過大；髖部缺失時仍用肩寬。
    scale = hypot(ls[0] - rs[0], ls[1] - rs[1])

    if scale < 1e-05:
        return ("NONE", "Shoulders unclear: face the camera")

    shoulder_width = scale
    hips = [points[i] for i in (23, 24)]
    side_facing_camera = False
    if all(
        min(hip.visibility, hip.presence) >= visibility
        and (hip.x != 0 or hip.y != 0)
        for hip in hips
    ):
        hip_y = (hips[0].y + hips[1].y) * height / 2
        shoulder_y = (ls[1] + rs[1]) / 2
        torso_height = max(0, hip_y - shoulder_y)
        # 只在雙眼可見、且肩寬相對軀幹明顯縮短時使用側身容差。
        eyes = [points[i] for i in (2, 5)]
        side_facing_camera = (
            torso_height > 1.5 * shoulder_width
            and all(min(eye.visibility, eye.presence) >= visibility
                    and (eye.x != 0 or eye.y != 0) for eye in eyes)
        )
        scale = max(scale, min(0.8 * torso_height, 1.4 * scale))

    # 二維叉積：利用正負號判斷點 c 在直線 a→b 的哪一側。
    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    # 計算某個點到線段 a-b 的最短距離。
    # 投影比例 t 限制在 0～1，避免把無限延伸的直線當作前臂。
    def distance(point, a, b):
        dx, dy = (b[0] - a[0], b[1] - a[1])

        t = max(
            0,
            min(
                1,
                ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy)
                / (dx * dx + dy * dy + 1e-09),
            ),
        )

        return hypot(point[0] - a[0] - t * dx, point[1] - a[1] - t * dy)

    # 計算左右前臂的長度。
    len_l = hypot(lw[0] - le[0], lw[1] - le[1])

    len_r = hypot(rw[0] - re[0], rw[1] - re[1])

    # 前臂短於肩寬的 20% 時不採用，避免重疊或座標異常。
    if min(len_l, len_r) < (0.1 if side_facing_camera else 0.2) * scale:
        return ("NONE", "Forearms unclear: move hands apart slightly")

    # 檢查前臂是否交叉或接近交叉。
    # 兩條前臂方向的夾角正弦絕對值；越接近 0 越平行。
    sine = abs(
        (lw[0] - le[0]) * (rw[1] - re[1])
        - (lw[1] - le[1]) * (rw[0] - re[0])
    ) / (len_l * len_r)

    # 兩線段互相跨越對方所在直線時，視為相交。
    # 後續還有 sine 門檻，因此平行或共線的手臂不會直接算 X。
    intersect = (
        cross(le, lw, re) * cross(le, lw, rw) <= 0
        and cross(re, rw, le) * cross(re, rw, lw) <= 0
    )

    # 取四個端點到另一條前臂線段的最小距離，作為接近程度。
    # 若線段確實相交，直接使用 intersect，不依賴這個距離。
    gap = min(
        distance(le, re, rw),
        distance(lw, re, rw),
        distance(re, le, lw),
        distance(rw, le, lw),
    )

    # 一般 X：前臂不能太平行，而且必須相交或距離小於肩寬 18%。
    crossed = (
        sine > (0.12 if side_facing_camera else 0.25)
        and (intersect or gap < (0.28 if side_facing_camera else 0.18) * scale)
    )

    # 肩線的平均 y 高度；沒有直接偵測頭頂或胸部區域。
    sy = (ls[1] + rs[1]) / 2

    # 肩膀的水平中心，作為雙手是否偏向身體一側的參考。
    sx = (ls[0] + rs[0]) / 2

    # 頭上叉叉：高度、中央位置與手腕靠攏程度。
    # 高舉條件三項都要符合：
    # 1. 較低的手腕仍高於肩線 0.2 個尺度。
    # 2. 手肘平均位置不能低於肩線超過 0.45 個尺度。
    # 3. 任一手肘不能低於肩線超過 0.7 個尺度。
    # 這是相對肩膀推估高舉，不是嚴格判斷手有沒有高於頭頂。
    # 共用正面與俯視容差；俯視時畫面中的手腕與肩線高度可能較接近。
    high = (
        max(lw[1], rw[1]) < sy - 0.2 * scale
        and (le[1] + re[1]) / 2 < sy + 0.45 * scale
        and max(le[1], re[1]) < sy + 0.7 * scale
    )

    # 計算兩手腕的中點。
    wrist_mid = ((lw[0] + rw[0]) / 2, (lw[1] + rw[1]) / 2)

    # 手腕中點離肩膀水平中心小於 0.75 個肩寬。
    centered = abs(wrist_mid[0] - sx) < (1.1 if side_facing_camera else 0.75) * scale

    # 兩手肘水平間距必須超過肩寬 35%，避免兩臂擠成一條線。
    elbows_apart = abs(le[0] - re[0]) > 0.35 * scale

    # 手腕水平間距小於手肘間距的 70%，且兩前臂的水平位移方向相反。
    # 兩項合用，檢查前臂是否大致朝彼此靠攏。
    converging = (
        abs(lw[0] - rw[0]) < 0.7 * abs(le[0] - re[0])
        and (lw[0] - le[0]) * (rw[0] - re[0]) < 0
    )

    # 兩手腕直線距離小於 0.8 個肩寬。
    # YOLO 只有手腕點；手掌已交叉時，手腕仍可能沒有交叉。
    wrists_close = hypot(lw[0] - rw[0], lw[1] - rw[1]) < 0.8 * scale

    # 兩條前臂各自都要有超過肩寬 12% 的水平位移。
    # 搭配 converging，避免把兩條幾乎垂直的手臂直接算成靠攏。
    inward_reach = (
        abs(lw[0] - le[0]) > 0.12 * scale
        and abs(rw[0] - re[0]) > 0.12 * scale
    )

    # 頭上 X 的替代條件：允許手掌附近交叉，骨架線未真正相交。
    # 方向、手肘間距、靠攏與水平位移都要符合，
    # 最後再要求線段接近（35% 肩寬）或手腕接近（80% 肩寬）。
    near_overhead_x = (
        sine > (0.08 if side_facing_camera else 0.15)
        and elbows_apart
        and converging
        and inward_reach
        and (gap < 0.35 * scale or wrists_close)
    )

    # 頭上動作：高舉 + 在中央 +（一般 X 或頭上替代條件）。
    # 先判斷頭上；成功就直接回傳，不再往下判斷胸前。
    if high and centered and (crossed or near_overhead_x):
        return ("OVERHEAD", "Overhead X detected")

    # 胸前仍要求一般 X；頭上的替代條件不會套用到胸前。
    if not crossed:
        if high:
            return ("NONE", "Arms high: overlap forearms into an X")

        return ("NONE", "No X: cross the FOREARMS, not only hands")

    # 胸前叉叉：手腕在胸前，且高於各自的手肘。
    # 兩手腕都必須比各自手肘高。
    raised = lw[1] < le[1] and rw[1] < re[1]

    if (
        raised
        # 兩手腕都必須低於「肩線上方 0.35 個肩寬」這條界線。
        and sy - 0.35 * scale < min(lw[1], rw[1])
        # 兩手腕都必須高於「肩線下方 1.15 個肩寬」這條界線。
        and (max(lw[1], rw[1]) < sy + 1.15 * scale)
        # 兩手肘都不能高於肩線超過 0.1 個尺度。
        and (min(le[1], re[1]) > sy - 0.1 * scale)
    ):
        return ("CHEST", "Chest X detected")

    return ("NONE", "X found: adjust height above head / at chest")


# 動作進度：頭上確認後，等待同一人接著完成胸前動作。
@dataclass
class SequenceDetector:
    hold: float = 0.25
    timeout: float = 5.0
    cooldown: float = 2.0
    stage: str = "WAIT_OVERHEAD"
    candidate: str = "NONE"
    since: float = 0.0
    armed: float = 0.0
    last_seen: float = -1.0
    blocked_until: float = 0.0
    last_match: float = -1.0
    accumulated: float = 0.0
    last_update: float = -1.0
    last_pose: str = "NONE"

    def update(self, pose, now, tracked=True):
        # 保存上一幀的姿勢，只有相鄰有效姿勢才累加停留時間。
        previous_pose = self.last_pose

        elapsed = (
            max(0, now - self.last_update) if self.last_update >= 0 else 0
        )

        self.last_update = now

        self.last_pose = pose

        # 可靠骨架中斷超過 0.8 秒，清除未完成的動作進度。
        if self.last_seen >= 0 and now - self.last_seen > 0.8:
            self.stage = "WAIT_OVERHEAD"

            self.candidate = "NONE"

        if tracked:
            self.last_seen = now

        # 冷卻期間不觸發新通報。
        if now < self.blocked_until:
            self.candidate = "NONE"

            return False

        if self.stage == "WAIT_CHEST" and now - self.armed > self.timeout:
            self.stage = "WAIT_OVERHEAD"

            self.candidate = "NONE"

        # 第一階段只等 OVERHEAD，第二階段只等 CHEST。
        expected = "OVERHEAD" if self.stage == "WAIT_OVERHEAD" else "CHEST"

        # 短暫 NONE 可暫停計時；超過約 0.3 秒未匹配，或出現其他姿勢，
        # 會清除這個動作的候選累積；已完成第一步仍受 5 秒總期限限制。
        if pose != expected:
            if now - self.last_match > 0.3 or pose not in (
                "NONE",
                expected,
            ):
                self.candidate = "NONE"

                self.accumulated = 0

            return False

        if self.candidate != pose or now - self.last_match > 0.8:
            self.accumulated = 0
        elif previous_pose == pose:
            # 單次最多增加 0.25 秒，避免長時間卡頓一次灌入大量有效時間。
            self.accumulated += min(elapsed, 0.25)

        self.candidate = pose

        self.last_match = now

        # 有效時間不足時繼續等待，還不能切換階段。
        if self.accumulated + 1e-09 < self.hold:
            return False

        if self.stage == "WAIT_OVERHEAD" and pose == "OVERHEAD":
            self.stage, self.armed = ("WAIT_CHEST", now)

            self.candidate = "NONE"
        elif self.stage == "WAIT_CHEST" and pose == "CHEST":
            self.stage = "WAIT_OVERHEAD"

            self.blocked_until = now + self.cooldown

            self.candidate = "NONE"

            return True

        return False


# 座標轉換：將 YOLO 的關節編號轉成姿勢判斷使用的格式。
# YOLO 原始 COCO 編號：肩 5/6、肘 7/8、腕 9/10、髖 11/12。
# 轉換成既有判斷函式的編號，並不是另外使用 MediaPipe 模型。
def adapt_keypoints(xy, confidence):
    points = [
        SimpleNamespace(x=0, y=0, visibility=0, presence=0)
        for _ in range(33)
    ]

    for source, target in (
        (1, 2),
        (2, 5),
        (0, 0),
        (5, 11),
        (6, 12),
        (7, 13),
        (8, 14),
        (9, 15),
        (10, 16),
        (11, 23),
        (12, 24),
    ):
        points[target] = SimpleNamespace(
            x=float(xy[source][0]),
            y=float(xy[source][1]),
            visibility=float(confidence[source]),
            presence=float(confidence[source]),
        )

    return points


# 骨架平滑：減少每個人的關節座標抖動。
# 每個人物 ID、每個關節都有獨立的短期記錄。
class SkeletonSmoother:
    """Short median filter plus time-based smoothing, independently per ID/joint.

    Missing/low-confidence joints remain missing; no invented hidden wrists.
    """

    def __init__(self):
        self.people = {}

    def update(self, identity, xy, confidence, now, threshold=0.25):
        for key in list(self.people):
            if now - self.people[key]["seen"] > 0.8:
                del self.people[key]

        person = self.people.setdefault(
            identity, {"seen": now, "joints": {}}
        )

        person["seen"] = now

        output = [list(point) for point in xy]

        for i, (point, score) in enumerate(zip(xy, confidence)):
            # 信心不足或座標缺失時不補點，也清除該關節的舊平滑狀態。
            if score < threshold or point[0] == point[1] == 0:
                person["joints"].pop(i, None)

                continue

            joint = person["joints"].get(i)

            if joint is None or now - joint["time"] > 0.35:
                joint = {
                    "history": deque(maxlen=3),
                    "value": list(point),
                    "time": now,
                }

                person["joints"][i] = joint

            history = joint["history"]

            # 保存最近最多 3 筆座標，再排除超過 0.2 秒的舊資料。
            history.append((now, float(point[0]), float(point[1])))

            while history and now - history[0][0] > 0.2:
                history.popleft()

            # 先取短期座標中位數，抑制單幀突然跳動。
            target = [
                median((item[axis + 1] for item in history))
                for axis in (0, 1)
            ]

            # 再依時間間隔做指數平滑；可能產生少量延遲。
            alpha = 1 - exp(-max(0.001, now - joint["time"]) / 0.055)

            if len(history) == 1:
                # 再依時間間隔做指數平滑；可能產生少量延遲。
                alpha = 1

            joint["value"] = [
                old + alpha * (new - old)
                for old, new in zip(joint["value"], target)
            ]

            joint["time"] = now

            output[i] = joint["value"][:]

        return output


# 多人管理：每個人物 ID 分別保存動作進度。
# 每個人各自有 SequenceDetector，避免 A 的頭上接到 B 的胸前。
class PeopleSequences:

    def __init__(self, hold=0.25, timeout=5, cooldown=2):
        self.timing = (hold, timeout, cooldown)

        self.people = {}

        self.seen = {}

    def update(self, observations, now):
        # 人物消失超過 0.8 秒就刪除進度；重新出現需從頭上動作開始。
        for identity in list(self.people):
            if now - self.seen[identity] > 0.8:
                del self.people[identity]

                del self.seen[identity]

        alerts = []

        for identity, (label, reliable) in observations.items():
            if identity not in self.people:
                self.people[identity] = SequenceDetector(*self.timing)

            self.seen[identity] = now

            if self.people[identity].update(label, now, reliable):
                alerts.append(identity)

        for identity in self.people.keys() - observations.keys():
            self.people[identity].update("NONE", now, False)

        return alerts


# 最終通報內容。
# 每次完成完整順序只回傳這一句，不輸出人物 ID 或中間提示。
def alert_message(identity):
    """Format the confirmed environment alert with a local timestamp.

    Args:
        identity: Tracker identity associated with the completed gesture.

    Returns:
        Timestamped alert details suitable for the backend event payload.
    """
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    return f"[{timestamp}] 環境有問題"


# 主程式：開啟鏡頭、追蹤人物、畫骨架與顯示狀態。
def main(sender=None):
    """Run environment gesture detection and send each confirmed alert.

    Args:
        sender: Optional edge sender, primarily for integrated execution and tests.

    Returns:
        None.
    """
    try:
        import cv2

        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError(
            "Install dependencies first: py -3.12 -m pip install -U ultralytics opencv-python lap"
        ) from exc

    if sender is None:
        sender = EdgeSender()

    cache = (
        Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")))
        / "EnvironmentGestureDetector"
        / "models"
    )

    cache.mkdir(parents=True, exist_ok=True)

    # 載入 YOLOv8n Pose；模型已存在時讀取本機檔案，首次才下載。
    model = YOLO(str(cache / "yolov8n-pose.pt"))

    people = PeopleSequences(
        HOLD_SECONDS, TIMEOUT_SECONDS, COOLDOWN_SECONDS
    )

    smoother = SkeletonSmoother()

    cap = cv2.VideoCapture(CAMERA)

    if not cap.isOpened():
        # 釋放攝影機，讓其他程式之後仍可開啟鏡頭。
        cap.release()

        raise RuntimeError(
            "Cannot open camera. Close other camera apps or change CAMERA at the top of this file."
        )

    recent = {}

    try:
        while True:
            ok, frame = cap.read()

            if not ok:
                raise RuntimeError("Cannot read camera frame.")

            frame = cv2.flip(frame, 1)

            # 同時取得多人骨架和追蹤 ID；persist 延續上一幀追蹤。
            # ByteTrack 以連續畫面中的位置/移動維持暫時 ID，不是人臉身分辨識。
            result = model.track(
                frame,
                persist=True,
                tracker="bytetrack.yaml",
                conf=0.3,
                imgsz=IMAGE_SIZE,
                verbose=False,
            )[0]

            # 使用單調時間計算秒數，避免系統時鐘調整影響動作計時。
            now = time.monotonic()

            observations = {}

            positions = {}

            reasons = {}

            skeletons = []

            if (
                result.boxes is not None
                and result.boxes.id is not None
                and (result.keypoints is not None)
                and (result.keypoints.conf is not None)
            ):
                identities = result.boxes.id.int().cpu().tolist()

                boxes = result.boxes.xyxy.cpu().tolist()

                xy = result.keypoints.xy.cpu().tolist()

                scores = result.keypoints.conf.cpu().tolist()

                for identity, box, kp, confidence in zip(
                    identities, boxes, xy, scores
                ):
                    kp = smoother.update(
                        identity,
                        kp,
                        confidence,
                        now,
                        KEYPOINT_CONFIDENCE,
                    )

                    skeletons.append((identity, kp, confidence))

                    # 確認此人的雙肩、雙肘、雙腕信心值皆達門檻。
                    reliable = all(
                        (
                            confidence[i] >= KEYPOINT_CONFIDENCE
                            for i in (5, 6, 7, 8, 9, 10)
                        )
                    )

                    label, reason = inspect_pose(
                        adapt_keypoints(kp, confidence),
                        visibility=KEYPOINT_CONFIDENCE,
                    )

                    reasons[identity] = reason

                    observations[identity] = (label, reliable)

                    positions[identity] = (
                        int(box[0]),
                        max(55, int(box[1])),
                    )

            # 只有同一 ID 的兩階段順序完成，才回傳 ID 並印出一次通報。
            for identity in people.update(observations, now):
                response = sender.send_environment(alert_message(identity))
                print(json.dumps(response, ensure_ascii=False), flush=True)

                # 保留原有事件時間記錄，不會重複印出通報。
                recent[identity] = now + 5

            recent = {
                identity: until
                for identity, until in recent.items()
                if until > now
            }

            # 關閉模型預設的文字標籤，只顯示人物框。
            boxes_only = result.new()

            boxes_only.boxes = result.boxes

            display = boxes_only.plot(labels=False, conf=False)

            cv2.imshow("Multi-person Environment Gesture", display)

            key = cv2.waitKey(1) & 255

            if (
                key in (27, ord("q"))
                or cv2.getWindowProperty(
                    "Multi-person Environment Gesture",
                    cv2.WND_PROP_VISIBLE,
                )
                < 1
            ):
                break
    finally:
        # 釋放攝影機，讓其他程式之後仍可開啟鏡頭。
        cap.release()

        cv2.destroyAllWindows()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"Error: {exc}", flush=True)

        raise SystemExit(1)

"""
Module nhận diện chai nước bằng TFLite EfficientDet-Lite0 INT8 dùng chung cho:
  1. Luồng Camera trực tiếp trên trang Điều hành (/api/camera/stream) — vẽ khung xanh/đỏ trực tiếp lên video.
  2. Bộ điều hướng tự hành (autonomous_navigator.py) — kích hoạt chu trình né chai nước 7 pha hình thang.
"""

import os
import threading
import time
import urllib.request
from collections import deque

import numpy as np

MODEL_FILENAME = "efficientdet_lite0_rpi.tflite"
MODEL_URL = (
    "https://storage.googleapis.com/download.tensorflow.org/models/tflite/"
    "task_library/object_detection/rpi/lite-model_efficientdet_lite0_detection_metadata_1.tflite"
)

# Các hằng số nhận diện chai nước (tối ưu cho cả chai nhựa trong suốt)
BOTTLE_IDS = {43}                    # COCO 90-class (0-indexed): 43 = bottle
BOTTLE_LIKE_IDS = {43, 45, 46, 85}   # bottle, wine glass, cup, vase (chai trong suốt/gần tâm hay bị gắn nhãn cup/vase)
SPRAY_CAN_IDS = {76}                 # D-CHEM 450ml (hình trụ đen bóng, EfficientDet-Lite0 nhận thành cell phone ID 76)
BOTTLE_CONF_THRESH = 0.18            # Ngưỡng nhạy ở vùng giữa tâm để bắt tốt chai nhựa trong suốt
BOTTLE_LIKE_CONF_THRESH = 0.24       # Ngưỡng cho nhóm hình trụ tương tự chai ở vùng giữa tâm
SPRAY_CAN_CONF_THRESH = 0.36         # Ngưỡng cao hơn cho D-CHEM để tránh báo nhầm hộp giấy/điện thoại mờ
SPRAY_CAN_MIN_ASPECT_HW = 1.60       # Chỉ nhận dáng trụ đứng cao (D-CHEM thực tế h/w ~ 3.22)
BOTTLE_EDGE_CONF_THRESH = 0.36       # Ngoài rìa giữ ngưỡng cao tránh báo nhầm
BOTTLE_FAST_CONF = 0.32              # Tin cậy >= 0.32 và chai to bằng khung chuẩn -> kích hoạt né ngay
OTHER_CONFLICT_THRESH = 0.52
MIN_ASPECT_HW = 0.65                 # Cho phép h/w >= 0.65 khi chai gần giữa tâm bị cắt phần đỉnh/đáy
MAX_ASPECT_HW = 5.50
NMS_IOU_THRESH = 0.45
CONFLICT_IOU_THRESH = 0.78           # Chỉ loại khi vật thể khác trùng rất khít (>= 78% IoU) và tin cậy cao hơn hẳn

# Khung chuẩn ở giữa màn hình: khi chai nước to bằng (>= 92%) khung này => vừa đủ khoảng cách để quẹo né
# (nằm trong vùng lấy nét rõ của camera OV5647, tránh để chai dí quá sát bị mờ ống kính)
TARGET_BOX_W = float(os.environ.get("ROBI_TARGET_BOX_W", "0.28"))
TARGET_BOX_H = float(os.environ.get("ROBI_TARGET_BOX_H", "0.72"))
TARGET_BOX_CX = 0.50
TARGET_BOX_CY = 0.52
TARGET_X1 = max(0.05, TARGET_BOX_CX - TARGET_BOX_W / 2.0)
TARGET_X2 = min(0.95, TARGET_BOX_CX + TARGET_BOX_W / 2.0)
TARGET_Y1 = max(0.04, TARGET_BOX_CY - TARGET_BOX_H / 2.0)
TARGET_Y2 = min(0.96, TARGET_BOX_CY + TARGET_BOX_H / 2.0)
TARGET_TRIGGER_RATIO = float(os.environ.get("ROBI_TARGET_TRIGGER_RATIO", "0.92"))

# Hành lang vùng giữa tâm (nếu tâm chai nằm trong vùng này hoặc chạm khung chuẩn ở giữa -> xét né)
BOTTLE_CENTER_MIN_X = 0.18
BOTTLE_CENTER_MAX_X = 0.82
BOTTLE_CONFIRM_HITS = 2
BOTTLE_STALE_SEC = 1.20

# Tham số tham khảo đo khoảng cách Pinhole (OV5647 320x240)
CAM_FX_PX = 280.0
CAM_FY_PX = 280.0
BOTTLE_REAL_HEIGHT_CM = 19.0
BOTTLE_REAL_WIDTH_CM = 6.0
CAM_NOSE_OFFSET_CM = 6.0
BOTTLE_AVOID_MIN_CM = 1.0
BOTTLE_AVOID_MAX_CM = float(os.environ.get("ROBI_BOTTLE_TRIGGER_CM", "28.0"))


def _resolve_model_path():
    """Ưu tiên dùng model đã tải sẵn trong test/models hoặc code/python/models."""
    py_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.abspath(os.path.join(py_dir, "..", ".."))
    candidates = [
        os.path.join(repo_root, "test", "models", MODEL_FILENAME),
        os.path.join(py_dir, "models", MODEL_FILENAME),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[1]


def _compute_iou(box_a, box_b):
    y1 = max(box_a[0], box_b[0])
    x1 = max(box_a[1], box_b[1])
    y2 = min(box_a[2], box_b[2])
    x2 = min(box_a[3], box_b[3])
    inter = max(0.0, y2 - y1) * max(0.0, x2 - x1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, box_a[2] - box_a[0]) * max(0.0, box_a[3] - box_a[1])
    area_b = max(0.0, box_b[2] - box_b[0]) * max(0.0, box_b[3] - box_b[1])
    return inter / max(1e-6, area_a + area_b - inter)


def _letterbox_image(cv2_mod, img, target_w, target_h):
    h, w = img.shape[:2]
    scale = min(target_w / float(w), target_h / float(h))
    new_w = int(round(w * scale))
    new_h = int(round(h * scale))
    pad_x = (target_w - new_w) // 2
    pad_y = (target_h - new_h) // 2

    canvas = np.full((target_h, target_w, 3), 114, dtype=np.uint8)
    interp = cv2_mod.INTER_AREA if (new_w < w or new_h < h) else cv2_mod.INTER_LINEAR
    canvas[pad_y:pad_y + new_h, pad_x:pad_x + new_w] = cv2_mod.resize(img, (new_w, new_h), interpolation=interp)
    return canvas, (pad_x, pad_y, new_w, new_h)


def _unletterbox_box(box, in_w, in_h, pad_info):
    pad_x, pad_y, new_w, new_h = pad_info
    ymin, xmin, ymax, xmax = box
    ymin = (ymin * in_h - pad_y) / float(new_h)
    ymax = (ymax * in_h - pad_y) / float(new_h)
    xmin = (xmin * in_w - pad_x) / float(new_w)
    xmax = (xmax * in_w - pad_x) / float(new_w)
    return np.clip([ymin, xmin, ymax, xmax], 0.0, 1.0)


def _get_dequant_tensor(itp, det):
    arr = np.squeeze(itp.get_tensor(det["index"]))
    scale, zp = det.get("quantization", (0.0, 0))
    if arr.dtype != np.float32 and scale and scale > 0:
        arr = (arr.astype(np.float32) - float(zp)) * float(scale)
    else:
        arr = arr.astype(np.float32)
    return arr


def _parse_outputs(itp, out_details):
    boxes = classes = scores = None
    cands = []
    for d in out_details:
        arr = _get_dequant_tensor(itp, d)
        name = d.get("name", "").lower()
        if arr.ndim == 2 and arr.shape[-1] == 4:
            boxes = arr
        elif arr.ndim == 0 or arr.size == 1:
            continue
        elif arr.ndim == 1:
            if "score" in name:
                scores = arr
            elif "class" in name or "categor" in name:
                classes = arr
            else:
                cands.append(arr)

    if (scores is None or classes is None) and len(cands) >= 2:
        c0, c1 = cands[0], cands[1]
        c0_is_int = bool(np.allclose(c0, np.round(c0), atol=1e-4))
        c1_is_int = bool(np.allclose(c1, np.round(c1), atol=1e-4))
        c0_in_01 = bool(np.min(c0) >= -0.05 and np.max(c0) <= 1.05)
        c1_in_01 = bool(np.min(c1) >= -0.05 and np.max(c1) <= 1.05)
        if c0_is_int and not c1_is_int:
            classes, scores = c0, c1
        elif c1_is_int and not c0_is_int:
            scores, classes = c0, c1
        elif c0_in_01 and not c1_in_01:
            scores, classes = c0, c1
        elif c1_in_01 and not c0_in_01:
            classes, scores = c0, c1
        else:
            classes, scores = c0, c1

    return boxes, classes, scores


def estimate_bottle_distance_cm(box, img_w=320.0, img_h=240.0):
    """Ước lượng khoảng cách từ MŨI XE tới chai nước (cm) bằng mô hình Pinhole (kết hợp Chiều cao + Bề rộng).
    Không phụ thuộc góc nghiêng camera và vẫn đo đúng khi chai ở rất gần (5-15cm) bị cắt đỉnh/đáy ảnh."""
    ymin, xmin, ymax, xmax = box
    w_px = max(4.0, float(xmax - xmin) * float(img_w))
    h_px = max(6.0, float(ymax - ymin) * float(img_h))

    d_width_cam = (BOTTLE_REAL_WIDTH_CM * CAM_FX_PX) / w_px
    d_height_cam = (BOTTLE_REAL_HEIGHT_CM * CAM_FY_PX) / h_px

    # Nếu chai bị cắt mép trên hoặc mép dưới (khi rất gần mũi xe) -> tin cậy hoàn toàn vào bề rộng chai
    vert_clipped = (ymin <= 0.03) or (ymax >= 0.97)
    if vert_clipped:
        d_cam = min(d_width_cam, d_height_cam)
    else:
        # Khi thấy trọn chai -> kết hợp mượt 65% chiều cao + 35% bề rộng
        d_cam = 0.65 * d_height_cam + 0.35 * d_width_cam

    d_nose = max(1.0, d_cam - CAM_NOSE_OFFSET_CM)
    return round(d_nose, 1)


def evaluate_target_match(box):
    """Đánh giá chai nước so với khung chuẩn ở giữa màn hình.
    Trả về (in_corridor, size_ratio, is_match):
      - in_corridor: tâm chai nằm trong hành lang giữa hoặc thân chai chạm khung chuẩn
      - size_ratio: tỉ lệ kích thước chai so với khung chuẩn (1.0 = to bằng đúng khung)
      - is_match: True khi chai ở giữa và to bằng/lớn hơn khung chuẩn -> đủ khoảng cách để quẹo
    """
    ymin, xmin, ymax, xmax = box
    cx = 0.5 * (xmin + xmax)
    bw = max(1e-4, xmax - xmin)
    bh = max(1e-4, ymax - ymin)

    overlap_x = (xmax >= TARGET_X1) and (xmin <= TARGET_X2)
    in_corridor = (BOTTLE_CENTER_MIN_X <= cx <= BOTTLE_CENTER_MAX_X) or overlap_x

    h_ratio = bh / max(1e-4, TARGET_BOX_H)
    w_ratio = bw / max(1e-4, TARGET_BOX_W)
    vert_clipped = (ymin <= 0.03) or (ymax >= 0.97)
    if vert_clipped:
        size_ratio = max(h_ratio, w_ratio)
    else:
        size_ratio = max(h_ratio, w_ratio * 0.92)

    is_match = bool(in_corridor and (size_ratio >= TARGET_TRIGGER_RATIO))
    return in_corridor, round(size_ratio, 3), is_match


def _draw_dashed_rect(cv2_mod, img, pt1, pt2, color, thickness=1, dash=7, gap=5):
    x1, y1 = pt1
    x2, y2 = pt2
    for x in range(x1, x2, dash + gap):
        cv2_mod.line(img, (x, y1), (min(x + dash, x2), y1), color, thickness)
        cv2_mod.line(img, (x, y2), (min(x + dash, x2), y2), color, thickness)
    for y in range(y1, y2, dash + gap):
        cv2_mod.line(img, (x1, y), (x1, min(y + dash, y2)), color, thickness)
        cv2_mod.line(img, (x2, y), (x2, min(y + dash, y2)), color, thickness)


class BottleDetector:
    """Bộ nhận diện chai nước TFLite an toàn đa luồng + khung chuẩn giữa tâm + tối ưu chai trong suốt."""

    def __init__(self, num_threads=2, target_fps=10.0):
        self.num_threads = num_threads
        self.min_infer_dt = 1.0 / max(1.0, float(target_fps))
        self._lock = threading.Lock()
        self._load_lock = threading.Lock()
        self._itp = None
        self._in_det = None
        self._out_det = None
        self._in_w = 320
        self._in_h = 320
        self._in_dtype = np.uint8
        self._clahe = None
        self._init_attempted = False
        self._model_loaded = False
        self._error = ""
        self._last_infer_t = 0.0
        self._last_debug_log_t = 0.0
        self._confirm_hits = 0
        self._last_detect_ts = 0.0
        self._smooth_dist_cm = None
        self._smooth_ratio = None
        self._miss_crop_counter = 0
        self._last_boxes = []  # list of (conf, box, in_corridor, is_close, dist_cm, size_ratio)
        self._state = {
            "ready": False,
            "model_loaded": False,
            "bottle_found": False,
            "bottle_any": False,
            "bottle_cx": 0.5,
            "bottle_h": 0.0,
            "bottle_ymax": 0.0,
            "bottle_dist_cm": 999.0,
            "bottle_size_ratio": 0.0,
            "bottle_conf": 0.0,
            "confirm_count": 0,
            "too_close": False,
            "error": "",
        }

    def ensure_loaded(self):
        with self._load_lock:
            if self._init_attempted:
                return self._model_loaded
            self._init_attempted = True

            Interpreter = None
            for mod_path in (
                "tflite_runtime.interpreter",
                "ai_edge_litert.interpreter",
                "tensorflow.lite.python.interpreter",
            ):
                try:
                    mod = __import__(mod_path, fromlist=["Interpreter"])
                    Interpreter = getattr(mod, "Interpreter", None)
                    if Interpreter is not None:
                        break
                except Exception:
                    continue

            if Interpreter is None:
                self._error = "Chưa cài tflite_runtime / ai_edge_litert"
                with self._lock:
                    self._state["error"] = self._error
                print(f"[BottleDetector] {self._error} -> Chỉ phát hình camera.")
                return False

            model_path = _resolve_model_path()
            try:
                if not os.path.exists(model_path):
                    os.makedirs(os.path.dirname(model_path), exist_ok=True)
                    print(f"[BottleDetector] Đang tải model nhận diện chai nước về {model_path}...")
                    urllib.request.urlretrieve(MODEL_URL, model_path)
                itp = Interpreter(model_path=model_path, num_threads=self.num_threads)
                itp.allocate_tensors()
                self._itp = itp
                self._in_det = itp.get_input_details()
                self._out_det = itp.get_output_details()
                self._in_h = int(self._in_det[0]["shape"][1])
                self._in_w = int(self._in_det[0]["shape"][2])
                self._in_dtype = self._in_det[0]["dtype"]
                self._model_loaded = True
                with self._lock:
                    self._state["ready"] = True
                    self._state["model_loaded"] = True
                    self._state["error"] = ""
                print(f"[BottleDetector] Đã nạp model EfficientDet-Lite0 ({self._in_w}x{self._in_h}).")
                return True
            except Exception as e:
                self._error = str(e)
                with self._lock:
                    self._state["error"] = self._error
                print(f"[BottleDetector] Lỗi nạp model: {e}")
                return False

    def reset_confirmation(self):
        with self._lock:
            self._confirm_hits = 0
            self._last_detect_ts = 0.0
            self._smooth_dist_cm = None
            self._smooth_ratio = None
            self._last_boxes = []
            self._state["bottle_found"] = False
            self._state["bottle_any"] = False
            self._state["bottle_h"] = 0.0
            self._state["bottle_ymax"] = 0.0
            self._state["bottle_dist_cm"] = 999.0
            self._state["bottle_size_ratio"] = 0.0
            self._state["bottle_conf"] = 0.0
            self._state["confirm_count"] = 0
            self._state["too_close"] = False

    def get_state(self):
        with self._lock:
            st = dict(self._state)
            # Tự hủy trạng thái cũ nếu quá 0.45s không có khung hình mới
            if st["too_close"] and self._last_detect_ts > 0.0 and (time.monotonic() - self._last_detect_ts) > BOTTLE_STALE_SEC:
                st["too_close"] = False
                st["bottle_found"] = False
            return st

    def process_frame(self, cv2_mod, bgr_frame):
        """Chạy nhận diện (theo nhịp TARGET_FPS) và vẽ khung nhận diện chai nước trực tiếp lên frame BGR."""
        if bgr_frame is None:
            return bgr_frame

        if not self._init_attempted:
            self.ensure_loaded()

        now = time.monotonic()
        if self._model_loaded and (now - self._last_infer_t) >= self.min_infer_dt:
            self._last_infer_t = now
            self._run_inference(cv2_mod, bgr_frame)

        return self._draw_overlay(cv2_mod, bgr_frame)

    def _enhance_for_transparent(self, cv2_mod, bgr_frame):
        """Tăng tương phản nhẹ trên kênh sáng L (chỉ dùng cho lượt quét phụ chai trong suốt)."""
        try:
            if self._clahe is None:
                self._clahe = cv2_mod.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8))
            lab = cv2_mod.cvtColor(bgr_frame, cv2_mod.COLOR_BGR2LAB)
            l_ch, a_ch, b_ch = cv2_mod.split(lab)
            l_enh = self._clahe.apply(l_ch)
            return cv2_mod.cvtColor(cv2_mod.merge((l_enh, a_ch, b_ch)), cv2_mod.COLOR_LAB2BGR)
        except Exception:
            return bgr_frame

    def _infer_rgb(self, cv2_mod, rgb_img):
        """Chạy 1 lượt TFLite trên ảnh RGB và trả về (boxes_norm, classes, scores)."""
        resized, pad_info = _letterbox_image(cv2_mod, rgb_img, self._in_w, self._in_h)
        if self._in_dtype == np.float32:
            inp = (np.expand_dims(resized, 0).astype(np.float32) - 127.5) / 127.5
        else:
            inp = np.expand_dims(resized, 0).astype(np.uint8)

        self._itp.set_tensor(self._in_det[0]["index"], inp)
        self._itp.invoke()
        boxes, classes, scores = _parse_outputs(self._itp, self._out_det)
        if boxes is None or classes is None or scores is None:
            return [], [], []
        boxes = boxes.copy()
        if boxes.size > 0 and np.max(boxes) > 2.0:
            boxes[:, [0, 2]] /= float(self._in_h)
            boxes[:, [1, 3]] /= float(self._in_w)
        unboxed = [_unletterbox_box(boxes[i], self._in_w, self._in_h, pad_info) for i in range(len(scores))]
        return unboxed, classes, scores

    def _run_inference(self, cv2_mod, bgr_frame):
        try:
            h, w = bgr_frame.shape[:2]
            # Lượt 1: Chạy trực tiếp trên ảnh gốc tự nhiên (đúng phân bố COCO của model INT8, không bị nhiễu hạt)
            rgb = cv2_mod.cvtColor(bgr_frame, cv2_mod.COLOR_BGR2RGB)
            unboxed, classes, scores = self._infer_rgb(cv2_mod, rgb)

            raw_bottles = []
            other_objs = []
            min_sc = min(BOTTLE_CONF_THRESH, OTHER_CONFLICT_THRESH)
            for i in range(len(scores)):
                sc = float(scores[i])
                if sc < min_sc:
                    continue
                cid = int(round(float(classes[i])))
                box = unboxed[i]
                cx = 0.5 * (float(box[1]) + float(box[3]))
                in_center = (BOTTLE_CENTER_MIN_X <= cx <= BOTTLE_CENTER_MAX_X) or (
                    float(box[3]) >= TARGET_X1 and float(box[1]) <= TARGET_X2
                )
                if cid in BOTTLE_IDS:
                    req_sc = BOTTLE_CONF_THRESH if in_center else BOTTLE_EDGE_CONF_THRESH
                    if sc >= req_sc:
                        raw_bottles.append((sc, box))
                elif cid in BOTTLE_LIKE_IDS and in_center and sc >= BOTTLE_LIKE_CONF_THRESH:
                    raw_bottles.append((sc, box))
                elif cid in SPRAY_CAN_IDS and in_center and sc >= SPRAY_CAN_CONF_THRESH:
                    bw = max(1e-6, float(box[3]) - float(box[1]))
                    bh = float(box[2]) - float(box[0])
                    if ((bh * h) / (bw * w)) >= SPRAY_CAN_MIN_ASPECT_HW:
                        raw_bottles.append((sc, box))
                elif cid not in BOTTLE_LIKE_IDS and cid not in SPRAY_CAN_IDS and sc >= OTHER_CONFLICT_THRESH:
                    other_objs.append((sc, cid, box))

            # Lượt 2 (Zoom vùng giữa): Nếu lượt 1 chưa thấy chai ở giữa -> crop phóng to vùng giữa từ ảnh gốc độ phân giải cao
            # Luân phiên ảnh gốc sạch (nhịp lẻ) và ảnh tăng tương phản nhẹ CLAHE (nhịp chẵn) để bắt mạnh chai nhựa trong suốt
            has_center_raw = any(
                (BOTTLE_CENTER_MIN_X <= 0.5 * (float(b[1]) + float(b[3])) <= BOTTLE_CENTER_MAX_X)
                for _, b in raw_bottles
            )
            if not has_center_raw:
                self._miss_crop_counter += 1
                cx1, cx2 = 0.18, 0.82
                cy1, cy2 = 0.04, 0.98
                px1, px2 = int(w * cx1), int(w * cx2)
                py1, py2 = int(h * cy1), int(h * cy2)
                if (px2 - px1) >= 40 and (py2 - py1) >= 40:
                    crop_bgr = bgr_frame[py1:py2, px1:px2]
                    if (self._miss_crop_counter % 2) == 0:
                        crop_bgr = self._enhance_for_transparent(cv2_mod, crop_bgr)
                    crop_rgb = cv2_mod.cvtColor(crop_bgr, cv2_mod.COLOR_BGR2RGB)
                    c_boxes, c_classes, c_scores = self._infer_rgb(cv2_mod, crop_rgb)
                    for i in range(len(c_scores)):
                        sc = float(c_scores[i])
                        if sc < BOTTLE_CONF_THRESH:
                            continue
                        cid = int(round(float(c_classes[i])))
                        if cid not in BOTTLE_LIKE_IDS and cid not in SPRAY_CAN_IDS:
                            continue
                        if cid in SPRAY_CAN_IDS:
                            if sc < SPRAY_CAN_CONF_THRESH:
                                continue
                            by1, bx1, by2, bx2 = c_boxes[i]
                            crop_aspect_hw = ((by2 - by1) * crop_bgr.shape[0]) / max(1.0, (bx2 - bx1) * crop_bgr.shape[1])
                            if crop_aspect_hw < SPRAY_CAN_MIN_ASPECT_HW:
                                continue
                        elif cid not in BOTTLE_IDS and sc < BOTTLE_LIKE_CONF_THRESH:
                            continue
                        by1, bx1, by2, bx2 = c_boxes[i]
                        mapped = np.array([
                            cy1 + by1 * (cy2 - cy1),
                            cx1 + bx1 * (cx2 - cx1),
                            cy1 + by2 * (cy2 - cy1),
                            cx1 + bx2 * (cx2 - cx1),
                        ], dtype=np.float32)
                        raw_bottles.append((sc, mapped))
            else:
                self._miss_crop_counter = 0

            filtered = []
            for sc, box in sorted(raw_bottles, key=lambda x: x[0], reverse=True):
                ymin, xmin, ymax, xmax = box
                bw = xmax - xmin
                bh = ymax - ymin
                if bw < 0.025 or bh < 0.05:
                    continue
                aspect_hw = (bh * h) / max(1.0, bw * w)
                if not (MIN_ASPECT_HW <= aspect_hw <= MAX_ASPECT_HW):
                    continue
                if any(_compute_iou(box, obox) >= CONFLICT_IOU_THRESH and osc >= (sc + 0.15) for osc, _, obox in other_objs):
                    continue
                if any(_compute_iou(box, kb) >= NMS_IOU_THRESH for _, kb in filtered):
                    continue
                filtered.append((sc, box))

            best_corridor = None
            annotated_boxes = []
            for sc, box in filtered:
                ymin, xmin, ymax, xmax = box
                cx = 0.5 * (xmin + xmax)
                bh = ymax - ymin
                in_corridor, size_ratio, frame_close = evaluate_target_match(box)
                dist_cm = estimate_bottle_distance_cm(box, img_w=w, img_h=h)
                annotated_boxes.append((sc, box, in_corridor, frame_close, dist_cm, size_ratio))
                if in_corridor:
                    # Ưu tiên chai có kích thước so với khung chuẩn lớn nhất (gần nhất)
                    if best_corridor is None or size_ratio > best_corridor[5]:
                        best_corridor = (sc, cx, bh, ymax, dist_cm, size_ratio, frame_close)

            now_ts = time.monotonic()
            with self._lock:
                self._last_boxes = annotated_boxes
                if best_corridor is not None:
                    sc, cx, bh, ymax, raw_dist_cm, raw_ratio, _ = best_corridor
                    self._last_detect_ts = now_ts
                    if self._smooth_dist_cm is None:
                        smooth_d = raw_dist_cm
                    else:
                        smooth_d = round(0.65 * raw_dist_cm + 0.35 * self._smooth_dist_cm, 1)
                    self._smooth_dist_cm = smooth_d

                    if self._smooth_ratio is None:
                        smooth_r = raw_ratio
                    else:
                        smooth_r = round(0.65 * raw_ratio + 0.35 * self._smooth_ratio, 3)
                    self._smooth_ratio = smooth_r

                    in_avoid_band = (smooth_r >= TARGET_TRIGGER_RATIO) or (raw_ratio >= TARGET_TRIGGER_RATIO and sc >= BOTTLE_FAST_CONF)
                    if in_avoid_band:
                        self._confirm_hits = min(self._confirm_hits + 1, 5)
                    else:
                        self._confirm_hits = max(0, self._confirm_hits - 1)
                    confirmed = (sc >= BOTTLE_FAST_CONF) or (self._confirm_hits >= BOTTLE_CONFIRM_HITS)
                    too_close = bool(in_avoid_band and confirmed)
                    self._state.update({
                        "ready": True,
                        "model_loaded": True,
                        "bottle_found": True,
                        "bottle_any": True,
                        "bottle_cx": float(cx),
                        "bottle_h": float(bh),
                        "bottle_ymax": float(ymax),
                        "bottle_dist_cm": float(smooth_d),
                        "bottle_size_ratio": float(smooth_r),
                        "bottle_conf": float(sc),
                        "confirm_count": self._confirm_hits,
                        "too_close": too_close,
                    })
                    if (now_ts - self._last_debug_log_t) >= 0.45:
                        self._last_debug_log_t = now_ts
                        print(
                            f"[Bottle] khung={smooth_r*100:.0f}% (nguong>={TARGET_TRIGGER_RATIO*100:.0f}%) "
                            f"dist~{smooth_d:.0f}cm cx={cx:.2f} conf={sc:.2f} NE={'YES' if too_close else 'no'}"
                        )
                else:
                    self._confirm_hits = max(0, self._confirm_hits - 1)
                    if self._confirm_hits == 0:
                        self._smooth_dist_cm = None
                        self._smooth_ratio = None
                    self._state.update({
                        "ready": True,
                        "model_loaded": True,
                        "bottle_found": False,
                        "bottle_any": len(annotated_boxes) > 0,
                        "bottle_h": 0.0,
                        "bottle_ymax": 0.0,
                        "bottle_dist_cm": 999.0,
                        "bottle_size_ratio": 0.0,
                        "bottle_conf": 0.0,
                        "confirm_count": self._confirm_hits,
                        "too_close": False,
                    })
        except Exception as e:
            with self._lock:
                self._state["error"] = str(e)

    def _draw_overlay(self, cv2_mod, bgr_frame):
        # Thu gọn ảnh hiển thị về 320x240 để phát MJPEG mượt nhẹ, trong khi AI đã quét trên ảnh gốc độ phân giải cao
        if bgr_frame.shape[1] > 320 or bgr_frame.shape[0] > 240:
            out = cv2_mod.resize(bgr_frame, (320, 240), interpolation=cv2_mod.INTER_AREA)
        else:
            out = bgr_frame.copy()
        h, w = out.shape[:2]

        with self._lock:
            boxes = list(self._last_boxes)
            is_triggered = bool(self._state.get("too_close", False))
            model_loaded = bool(self._model_loaded)
            err_msg = str(self._state.get("error", "") or "")

        if not model_loaded:
            banner = "AI OFF: Chua cai TFLite" if err_msg else "AI: Dang nap model..."
            cv2_mod.rectangle(out, (0, h - 22), (w, h), (30, 30, 30), -1)
            cv2_mod.putText(
                out, banner, (6, h - 6),
                cv2_mod.FONT_HERSHEY_SIMPLEX, 0.44, (60, 120, 255), 1, cv2_mod.LINE_AA
            )

        # Khung chuẩn ở giữa màn hình: chai nước to bằng khung này => vừa đủ khoảng cách để quẹo né
        tx1 = int(w * TARGET_X1)
        ty1 = int(h * TARGET_Y1)
        tx2 = int(w * TARGET_X2)
        ty2 = int(h * TARGET_Y2)
        t_color = (48, 59, 255) if is_triggered else (255, 210, 50)
        _draw_dashed_rect(cv2_mod, out, (tx1, ty1), (tx2, ty2), t_color, thickness=1, dash=6, gap=4)

        # 4 góc chữ L đậm để người vận hành dễ căn khoảng cách trực quan
        corner = max(10, min(16, (tx2 - tx1) // 4))
        cv2_mod.line(out, (tx1, ty1), (tx1 + corner, ty1), t_color, 2)
        cv2_mod.line(out, (tx1, ty1), (tx1, ty1 + corner), t_color, 2)
        cv2_mod.line(out, (tx2, ty1), (tx2 - corner, ty1), t_color, 2)
        cv2_mod.line(out, (tx2, ty1), (tx2, ty1 + corner), t_color, 2)
        cv2_mod.line(out, (tx1, ty2), (tx1 + corner, ty2), t_color, 2)
        cv2_mod.line(out, (tx1, ty2), (tx1, ty2 - corner), t_color, 2)
        cv2_mod.line(out, (tx2, ty2), (tx2 - corner, ty2), t_color, 2)
        cv2_mod.line(out, (tx2, ty2), (tx2, ty2 - corner), t_color, 2)

        t_label = "QUAY NE!" if is_triggered else "KHUNG NE"
        cv2_mod.putText(
            out, t_label, (tx1 + 2, max(14, ty1 - 5)),
            cv2_mod.FONT_HERSHEY_SIMPLEX, 0.42, t_color, 1, cv2_mod.LINE_AA
        )

        for sc, box, in_corridor, is_close, dist_cm, size_ratio in boxes:
            ymin, xmin, ymax, xmax = box
            x1 = max(0, int(xmin * w))
            y1 = max(0, int(ymin * h))
            x2 = min(w - 1, int(xmax * w))
            y2 = min(h - 1, int(ymax * h))
            pct = int(round(size_ratio * 100))
            color = (48, 59, 255) if is_close else (60, 210, 80)
            cv2_mod.rectangle(out, (x1, y1), (x2, y2), color, 2)
            label = f"NE! {pct}%" if is_close else f"CHAI {pct}%"
            ty = max(16, y1 - 6)
            cv2_mod.putText(out, label, (x1, ty), cv2_mod.FONT_HERSHEY_SIMPLEX, 0.46, color, 2, cv2_mod.LINE_AA)

        return out

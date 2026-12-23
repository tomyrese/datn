"""
Bộ Điều Hướng Tự Hành Thời Gian Thực (Real-Time Autonomous Line-Following & Obstacle-Avoidance Navigator)
Đồng bộ 100% với:
  - Phần cứng Bo mạch Carrier 2 Lớp Pi 4 (58.5 x 36.85 mm):
      * 4 Động cơ 4WD: U_TB1 (GPIO 13/26/19) & U_TB2 (GPIO 12/16/20)
      * 2 Cảm biến Siêu âm HC-SR04: U_US1 Trái (GPIO 17/27) & U_US2 Phải (GPIO 23/24)
      * 3 Kênh Cảm biến Dò Line TCRT5000: U_LINE (GPIO 10/9/11)
  - Sơ đồ 2D Mặt bằng Tầng 1 MegaMall (viewBox 960 x 600)

Tính năng cốt lõi:
  1. Lập kế hoạch lộ trình ngắn nhất (BFS) trên đồ thị mạng vạch line Tầng 1.
  2. Bám vạch line 3 mắt TCRT5000 (0-1-0 thẳng, 1-0-0/1-1-0 bẻ trái, 0-0-1/0-1-1 bẻ phải).
  3. Phát hiện vật cản bằng 2 cảm biến siêu âm -> Chuyển trạng thái né vật cản:
     AVOID_TURN_OUT -> AVOID_PASS_SIDE -> AVOID_TURN_BACK -> REJOIN_SEARCH -> REJOIN_ALIGN -> FOLLOW_LINE.
  4. Phát hiện ngã rẽ (1-1-1) -> Khớp lại vị trí thực tế (Re-Localization Snap) lên tọa độ chuẩn của nút ngã rẽ
     trên bản đồ 2D (triệt tiêu sai số odometry tích lũy), sau đó tự rẽ theo hướng nhánh tiếp theo.
  5. Hỗ trợ chạy song song cả Phần cứng Raspberry Pi 4 thật lẫn Mô phỏng vật lý thời gian thực trên PC.
"""

import math
import time
import threading
from collections import deque

# ==============================================================================
# 1. ĐỒ THỊ MẠNG LINE & NGÃ RẼ TẦNG 1 (KHỚP 100% TỌA ĐỘ SVG 960 x 600)
# ==============================================================================
# Quy ước góc hướng (heading, độ):
#   0° = Hướng Bắc (Y giảm)
#  90° = Hướng Đông (X tăng)
# 180° = Hướng Nam (Y tăng)
# 270° = Hướng Tây (X giảm)

MAP_NODES = {
    # 1 Điểm chính (bên phải) + 3 Điểm phụ (nhánh trên giữa: Shop quần áo, nhánh dưới giữa: Katinat, nhánh dưới trái: KFC) + 2 Ngã rẽ (1-1-1)
    "MAIN":   {"x": 1000.0, "y": 420.0, "label": "Điểm chính", "is_junction": False},
    "J_MID":  {"x": 590.0,  "y": 420.0, "label": "Ngã rẽ 1",   "is_junction": True, "junction_no": 1},
    "J_LEFT": {"x": 200.0,  "y": 420.0, "label": "Ngã rẽ 2",   "is_junction": True, "junction_no": 2},
    "SUB_1":  {"x": 590.0,  "y": 710.0, "label": "Điểm phụ 1", "is_junction": False},
    "SUB_2":  {"x": 200.0,  "y": 710.0, "label": "Điểm phụ 2", "is_junction": False},
    "SUB_3":  {"x": 590.0,  "y": 130.0, "label": "Điểm phụ 3", "is_junction": False},
}

MAP_EDGES = [
    ("MAIN", "J_MID"),
    ("J_MID", "J_LEFT"),
    ("J_MID", "SUB_1"),
    ("J_MID", "SUB_3"),
    ("J_LEFT", "SUB_2"),
]

# Ánh xạ tên điểm trên Website sang Node ID
STORE_NAME_TO_NODE = {
    "Điểm chính": "MAIN",
    "Diem chinh": "MAIN",
    "Quầy Lễ tân": "MAIN",
    "Điểm phụ 1": "SUB_1",
    "Diem phu 1": "SUB_1",
    "Katinat": "SUB_1",
    "Điểm phụ 2": "SUB_2",
    "Diem phu 2": "SUB_2",
    "KFC": "SUB_2",
    "Điểm phụ 3": "SUB_3",
    "Diem phu 3": "SUB_3",
    "Shop quần áo": "SUB_3",
    "Ngã rẽ 1": "J_MID",
    "Ngã rẽ 2": "J_LEFT",
}

# Danh sách kề đồ thị
ADJACENCY = {nid: [] for nid in MAP_NODES}
for u, v in MAP_EDGES:
    ADJACENCY[u].append(v)
    ADJACENCY[v].append(u)


def normalize_angle(deg):
    a = deg % 360.0
    return a + 360.0 if a < 0 else a


def shortest_angle_diff(from_deg, to_deg):
    diff = (to_deg - from_deg) % 360.0
    if diff > 180.0:
        diff -= 360.0
    elif diff < -180.0:
        diff += 360.0
    return diff


def edge_heading(n1, n2):
    p1, p2 = MAP_NODES[n1], MAP_NODES[n2]
    dx = p2["x"] - p1["x"]
    dy = p2["y"] - p1["y"]
    return normalize_angle(math.degrees(math.atan2(dx, -dy)))


def find_shortest_path(start_node, goal_node):
    if start_node == goal_node:
        return [start_node]
    q = deque([[start_node]])
    visited = {start_node}
    while q:
        path = q.popleft()
        curr = path[-1]
        for nxt in ADJACENCY.get(curr, []):
            if nxt == goal_node:
                return path + [nxt]
            if nxt not in visited:
                visited.add(nxt)
                q.append(path + [nxt])
    return [start_node]


def find_nearest_node(x, y):
    best_id = "MAIN"
    best_d = 1e9
    for nid, n in MAP_NODES.items():
        d = math.hypot(n["x"] - x, n["y"] - y)
        if d < best_d:
            best_d = d
            best_id = nid
    return best_id, best_d


def point_to_segment_dist(px, py, x1, y1, x2, y2):
    vx, vy = x2 - x1, y2 - y1
    l2 = vx * vx + vy * vy
    if l2 < 1e-6:
        return math.hypot(px - x1, py - y1), x1, y1
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2))
    proj_x = x1 + t * vx
    proj_y = y1 + t * vy
    return math.hypot(px - proj_x, py - proj_y), proj_x, proj_y


# ==============================================================================
# 2. BỘ ĐIỀU HƯỚNG TỰ HÀNH THỜI GIAN THỰC (REAL-TIME FSM ENGINE)
# ==============================================================================
class AutonomousNavigator:
    """
    Quản lý vòng lặp tự hành 20 Hz (dt = 0.05s):
      - Bám vạch line 3 mắt TCRT5000
      - Tự động né vật cản bằng 2 siêu âm HC-SR04 -> tính toán quay lại bám line
      - Nhận diện ngã rẽ (1-1-1) -> hiệu chỉnh (snap) lại vị trí chuẩn trên bản đồ 2D -> rẽ đúng nhánh
      - Cập nhật trực tiếp robot_state cho WebSocket/HTTP Polling thời gian thực
    """

    # Quy đổi hiển thị icon trên bản đồ 1200x760 khớp nhịp di chuyển thực tế (ở PWM 26% -> ~35 px/s)
    PX_PER_CM = 0.50
    MAX_SPEED_PX_S = 135.0
    TURN_RATE_DEG_S = 110.0

    # Ngưỡng siêu âm né vật cản (cm)
    AVOID_TRIGGER_CM = 28.0
    DANGER_STOP_CM = 14.0

    STATE_LABELS = {
        "IDLE": "Đứng yên (Sẵn sàng)",
        "FOLLOW_LINE": "Đang bám vạch line",
        "AVOID_TURN_OUT": "Phát hiện vật cản → Đánh lái né",
        "AVOID_PASS_SIDE": "Đang vượt ngang qua vật cản",
        "AVOID_TURN_BACK": "Tính toán góc quay lại vạch line",
        "REJOIN_SEARCH": "Đang dò tìm & bắt lại vạch line",
        "REJOIN_ALIGN": "Đã bắt lại line → Căn chỉnh hướng",
        "HW_AVOID_CHECK": "Phát hiện chai nước → Kiểm tra hai bên",
        "HW_AVOID_BLOCKED": "Hai bên đang vướng → Chờ đường thoáng",
        "HW_AVOID_LEAVE_TURN": "Đang đánh lái tránh chai nước",
        "HW_AVOID_LEAVE_FWD": "Đang đi ngang tránh chai nước",
        "HW_AVOID_STRAIGHTEN": "Đang trả lái song song",
        "HW_AVOID_PASS": "Đang vượt qua chai nước",
        "HW_AVOID_RETURN_TURN": "Đang quay trở lại đường đi",
        "HW_AVOID_RETURN_SEARCH": "Đang tìm lại vạch line",
        "HW_AVOID_ALIGN_STEP": "Đang vào tâm vạch line",
        "HW_AVOID_ALIGN_PIVOT": "Đang căn thẳng hướng đi",
        "TURNING_AT_JUNCTION": "Đang rẽ tại ngã rẽ theo lộ trình",
        "ARRIVED": "Đã đến đúng vị trí đích",
        "EMERGENCY_STOP": "DỪNG KHẨN CẤP",
    }

    # Hằng số né chai nước hình thang 7 pha trên phần cứng thật
    # Dùng xoay tại chỗ đối xứng (+30% / -30%) tránh kẹt bánh trong ở 14%, kết hợp đo siêu âm 22Hz bên phía chai
    HW_SIDE_CLEAR_CM = 30.0
    HW_SIDE_DANGER_CM = 16.0
    HW_BOTTLE_BESIDE_CM = 40.0
    HW_RETURN_BLOCK_CM = 32.0
    HW_AVOID_SPEED = 26
    HW_AVOID_SEARCH_SPEED = 22
    HW_TURN_OUTER = 30
    HW_TURN_INNER = -30
    HW_LEAVE_TURN_T = 0.42
    HW_LEAVE_FWD_T = 0.68
    HW_STRAIGHTEN_RATIO = 1.00
    HW_MIN_PASS_T = 1.05
    HW_MIN_PASS_NO_SONAR_T = 1.65
    HW_MAX_PASS_T = 4.80
    HW_TAIL_CLEAR_T = 0.60
    HW_RETURN_TURN_T = 0.42
    HW_MAX_RETURN_SEARCH_T = 3.20
    HW_ALIGN_STEP_FWD_T = 0.16
    HW_ALIGN_PIVOT_SPEED = 30
    HW_MIN_ALIGN_PIVOT_T = 0.18
    HW_MAX_ALIGN_PIVOT_T = 0.85
    HW_AVOID_COOLDOWN_T = 2.00

    def __init__(self, robot_hw, sonar_hw, line_hw, robot_state, log_callback=None, camera_provider=None):
        self.robot_hw = robot_hw
        self.sonar_hw = sonar_hw
        self.line_hw = line_hw
        self.robot_state = robot_state
        self.log_cb = log_callback
        self.camera_provider = camera_provider

        self.lock = threading.RLock()
        self.is_hardware = bool(
            (sonar_hw and getattr(sonar_hw, "is_hardware", False))
            or (line_hw and getattr(line_hw, "is_hardware", False))
        )

        # Trạng thái tự hành
        self.enabled = False
        self.patrol_mode = False
        self.patrol_stops = [
            "Điểm phụ 3", "Điểm phụ 1", "Điểm phụ 2", "Điểm chính"
        ]
        self.patrol_idx = 0

        self.fsm_state = "IDLE"
        self.path_nodes = []
        self.path_idx = 0
        self.target_name = None
        self.current_node = "MAIN"

        # Tọa độ & hướng thực tế trên map (đồng bộ 2 chiều với robot_state)
        self.x = float(robot_state.get("map_x", 1000.0))
        self.y = float(robot_state.get("map_y", 420.0))
        self.heading = float(robot_state.get("heading", 270.0))
        self.speed = int(robot_state.get("speed", 26))

        # Bộ nhớ né vật cản & tính toán quay lại line
        self.avoid_side = 1          # +1: né sang Phải (+deg), -1: né sang Trái (-deg)
        self.line_ref_heading = 270.0
        self.line_ref_start = (1000.0, 420.0)
        self.line_ref_end = (590.0, 420.0)
        self.avoid_target_heading = 0.0
        self.avoid_phase_dist = 0.0
        self.avoid_lateral_offset = 0.0
        self.rejoin_timer = 0.0

        # Trạng thái né chai nước 7 pha hình thang (phần cứng thật)
        self.hw_avoid_start = 0.0
        self.hw_avoid_dir = -1
        self.hw_leave_turn_t = self.HW_LEAVE_TURN_T
        self.hw_straighten_dir = 1
        self.hw_straighten_dur = self.HW_LEAVE_TURN_T * self.HW_STRAIGHTEN_RATIO
        self.hw_return_aborts = 0
        self.hw_saw_beside = False
        self.hw_cleared_at = None
        self.hw_avoid_cooldown_until = 0.0
        self.hw_avoid_count = 0

        # Bộ nhớ ngã rẽ & hiệu chỉnh vị trí (Re-localization)
        self.last_junction_id = None
        self.last_junction_time = 0.0
        self.all_black_ticks = 0
        self.corner_l_ticks = 0
        self.no_line_ticks = 0
        self.waiting_leave_junction = False
        self.last_snap_info = None
        self.turn_target_heading = 0.0
        self.turn_angle_abs = 90.0
        self.turn_elapsed = 0.0
        self.turn_left_old_line = False
        self.turn_skip_step_fwd = False    # True khi bắt góc L bằng hết vạch (0,0,0) -> tâm xe đã ở đúng góc, xoay luôn không nhích thêm
        self.face_home_after = False       # True: khi về tới Điểm chính tự quay 180° đứng sẵn tư thế ban đầu (270°)
        self.post_arrival_turn = False     # Đang xoay 180° định vị lại hướng ban đầu tại Điểm chính
        self.segment_start_time = 0.0
        self.last_us_read_time = 0.0
        self.last_us_left = 120.0
        self.last_us_right = 120.0
        self.us_read_left_next = True
        self.drift_px = 0.0
        self.actual_trail = deque(maxlen=160)

        # Vật cản động (dùng cho test/demo mô phỏng trên PC hoặc ghi nhận vật cản phát hiện được)
        # Mỗi phần tử: {"id": "OBS-1", "x": 460, "y": 200, "r": 16, "label": "Vật cản"}
        self.obstacles = []
        self._obs_counter = 1

        # Khởi tạo thông số đồ thị vào robot_state
        self._sync_state_locked(45.0, 48.0, {"left": 0, "center": 1, "right": 0})

        # Khởi chạy thread điều khiển 20 Hz
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._control_loop, daemon=True)
        self._thread.start()

    def _log(self, category, msg, level="INFO"):
        if self.log_cb:
            try:
                self.log_cb(category, msg, level)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # API ĐIỀU KHIỂN TỪ SERVER / WEB
    # ------------------------------------------------------------------
    def get_map_graph(self):
        return {
            "nodes": MAP_NODES,
            "edges": MAP_EDGES,
            "stores": STORE_NAME_TO_NODE,
        }

    def start_navigation(self, target_name, patrol=False, face_home_after=False):
        """Lập lộ trình bám line tới điểm đích và kích hoạt vòng lặp tự hành"""
        with self.lock:
            target_node = STORE_NAME_TO_NODE.get(target_name)
            if not target_node:
                # Thử tìm khớp gần đúng
                for k, v in STORE_NAME_TO_NODE.items():
                    if k.lower() in target_name.lower() or target_name.lower() in k.lower():
                        target_node = v
                        target_name = k
                        break
            if not target_node:
                target_node = "MAIN"
                target_name = "Điểm chính"

            start_node, dist_to_node = find_nearest_node(self.x, self.y)
            path = find_shortest_path(start_node, target_node)

            # Nếu robot đang đứng gần start_node nhưng đã nằm trên đoạn giữa start_node và path[1], bỏ qua start_node
            if len(path) >= 2 and dist_to_node > 12.0:
                p0 = MAP_NODES[path[0]]
                p1 = MAP_NODES[path[1]]
                d_seg, _, _ = point_to_segment_dist(self.x, self.y, p0["x"], p0["y"], p1["x"], p1["y"])
                if d_seg < 25.0:
                    path = path[1:]

            self.target_name = target_name
            self.path_nodes = path
            self.path_idx = 0
            self.patrol_mode = patrol
            # Hễ đích là Điểm chính (MAIN) -> sau khi về tới nơi luôn tự quay 180° đứng hướng 270° sẵn sàng đi tiếp
            self.face_home_after = bool((target_node == "MAIN") and not patrol)
            self.post_arrival_turn = False
            self.enabled = True
            self.all_black_ticks = 0
            self.corner_l_ticks = 0
            self.no_line_ticks = 0
            self.waiting_leave_junction = False
            self.segment_start_time = time.time()
            self.actual_trail.clear()
            self.actual_trail.append([round(self.x, 1), round(self.y, 1)])

            if len(self.path_nodes) == 1 and math.hypot(
                MAP_NODES[self.path_nodes[0]]["x"] - self.x,
                MAP_NODES[self.path_nodes[0]]["y"] - self.y
            ) < 12.0:
                self.fsm_state = "ARRIVED"
                self.enabled = False
                self._stop_motors()
                self._sync_state_locked(45.0, 48.0, {"left": 0, "center": 1, "right": 0})
                return {"success": True, "path": self.path_nodes, "message": f"Bé Robi đang ở ngay {target_name}!"}

            # Tính hướng ban đầu về node tiếp theo
            nxt_node = self.path_nodes[0]
            if math.hypot(MAP_NODES[nxt_node]["x"] - self.x, MAP_NODES[nxt_node]["y"] - self.y) < 10.0 and len(self.path_nodes) > 1:
                self.path_idx = 1
                nxt_node = self.path_nodes[1]

            nx, ny = MAP_NODES[nxt_node]["x"], MAP_NODES[nxt_node]["y"]
            desired = normalize_angle(math.degrees(math.atan2(nx - self.x, -(ny - self.y))))
            self.line_ref_heading = desired
            self.turn_target_heading = desired

            if abs(shortest_angle_diff(self.heading, desired)) > 20.0:
                self.turn_angle_abs = abs(shortest_angle_diff(self.heading, desired))
                self.turn_elapsed = 0.0
                self.turn_left_old_line = False
                self.turn_skip_step_fwd = False
                self.fsm_state = "TURNING_AT_JUNCTION"
            else:
                self.fsm_state = "FOLLOW_LINE"

            if self.robot_hw:
                self.robot_hw.enable()
            if self.camera_provider is not None:
                try:
                    self.camera_provider.set_nav_active(True)
                except Exception:
                    pass

            self._log(
                "TỰ HÀNH",
                f"Bắt đầu bám line tới '{target_name}' qua {len(self.path_nodes)} nút: {' → '.join(self.path_nodes)}.",
                "INFO",
            )
            return {
                "success": True,
                "target": target_name,
                "path": self.path_nodes,
                "state": self.fsm_state,
            }

    def set_camera_provider(self, provider):
        """Gắn LiveCameraStreamer để nhận trạng thái nhận diện chai nước và tự bật/tắt camera khi tự hành."""
        self.camera_provider = provider

    def _drive_lr_pct(self, left_pct, right_pct):
        """Điều khiển độc lập 2 bên bánh theo tốc độ có dấu (-100..100%) cho các pha né chai nước."""
        if not self.robot_hw:
            return
        if left_pct > 0:
            self.robot_hw.left.forward(int(left_pct))
        elif left_pct < 0:
            self.robot_hw.left.reverse(int(abs(left_pct)))
        else:
            self.robot_hw.left.stop()

        if right_pct > 0:
            self.robot_hw.right.forward(int(right_pct))
        elif right_pct < 0:
            self.robot_hw.right.reverse(int(abs(right_pct)))
        else:
            self.robot_hw.right.stop()

    def _hw_turn_lr(self, direction, outer=None, inner=None):
        """direction < 0: xoay TRÁI | direction > 0: xoay PHẢI."""
        o = self.HW_TURN_OUTER if outer is None else outer
        i = self.HW_TURN_INNER if inner is None else inner
        return (i, o) if direction < 0 else (o, i)

    def start_patrol(self):
        with self.lock:
            self.patrol_mode = True
            self.patrol_idx = 0
            first_target = self.patrol_stops[0]
        return self.start_navigation(first_target, patrol=True)

    def stop_navigation(self, emergency=False):
        with self.lock:
            self.enabled = False
            self.patrol_mode = False
            self.fsm_state = "EMERGENCY_STOP" if emergency else "IDLE"
            self._stop_motors(brake=True, disable=emergency)
            if self.camera_provider is not None:
                try:
                    self.camera_provider.set_nav_active(False)
                except Exception:
                    pass
            self._sync_state_locked(
                self.robot_state.get("ultrasonic_left_cm", 45.0),
                self.robot_state.get("ultrasonic_right_cm", 48.0),
                self.robot_state.get("line_sensor", {"left": 0, "center": 1, "right": 0}),
            )

    def set_initial_station(self, station_name):
        """Đặt vị trí ban đầu của robot tại Điểm chính / Điểm phụ 1 / Điểm phụ 2 (mặt hướng vào tuyến line)."""
        with self.lock:
            node_id = STORE_NAME_TO_NODE.get(station_name)
            if not node_id:
                for k, v in STORE_NAME_TO_NODE.items():
                    if k.lower() == str(station_name).strip().lower():
                        node_id = v
                        station_name = k
                        break
            if not node_id or node_id not in MAP_NODES:
                return {"success": False, "error": f"Không tìm thấy điểm '{station_name}' trên bản đồ."}

            pt = MAP_NODES[node_id]
            default_headings = {
                "MAIN": 270.0,   # Quay mặt hướng Tây dọc theo tuyến chính
                "SUB_1": 0.0,    # Quay mặt hướng Bắc ra Ngã rẽ 1
                "SUB_2": 0.0,    # Quay mặt hướng Bắc ra Ngã rẽ 2
                "SUB_3": 180.0,  # Quay mặt hướng Nam ra Ngã rẽ 1 (từ Shop quần áo)
                "J_MID": 270.0,
                "J_LEFT": 180.0,
            }
            hdg = default_headings.get(node_id, 270.0)

            self.enabled = False
            self.patrol_mode = False
            self.face_home_after = False
            self.post_arrival_turn = False
            self.fsm_state = "IDLE"
            self.path_nodes = []
            self.path_idx = 0
            self.target_name = None
            self.x = float(pt["x"])
            self.y = float(pt["y"])
            self.heading = hdg
            self.line_ref_heading = hdg
            self.current_node = node_id
            self.all_black_ticks = 0
            self.corner_l_ticks = 0
            self.no_line_ticks = 0
            self.waiting_leave_junction = False
            self.drift_px = 0.0
            self.actual_trail.clear()
            self.actual_trail.append([round(self.x, 1), round(self.y, 1)])
            self._stop_motors(brake=True)
            self.robot_state["direction"] = "Đứng yên"
            self.robot_state["status_text"] = f"Sẵn sàng tại {pt['label']}"
            self._sync_state_locked(self.last_us_left, self.last_us_right, {"left": 0, "center": 1, "right": 0})
            self._log("VỊ TRÍ BAN ĐẦU", f"Đã đặt vị trí ban đầu của robot tại {pt['label']} (hướng {hdg:.0f}°).", "INFO")
            return {
                "success": True,
                "station": pt["label"],
                "node": node_id,
                "map_x": round(self.x, 1),
                "map_y": round(self.y, 1),
                "heading": hdg,
                "message": f"Đã đặt vị trí ban đầu của robot tại {pt['label']}.",
            }

    def sync_manual_pose(self, x, y, heading):
        """Gọi khi người dùng lái thủ công WASD/Joystick để đồng bộ vị trí vào bộ điều hướng"""
        with self.lock:
            self.enabled = False
            self.patrol_mode = False
            self.fsm_state = "IDLE"
            self.x = float(x)
            self.y = float(y)
            self.heading = normalize_angle(float(heading))
            nid, _ = find_nearest_node(self.x, self.y)
            self.current_node = nid

    def add_obstacle(self, x=None, y=None, radius=15.0):
        """Đặt vật cản trên bản đồ (nếu không truyền tọa độ, tự đặt ngay phía trước mũi robot trên line)"""
        with self.lock:
            if x is None or y is None:
                rad = math.radians(self.heading)
                ox = max(70.0, min(890.0, self.x + math.sin(rad) * 78.0))
                oy = max(70.0, min(530.0, self.y - math.cos(rad) * 78.0))
            else:
                ox, oy = float(x), float(y)

            obs = {
                "id": f"OBS-{self._obs_counter}",
                "x": round(ox, 1),
                "y": round(oy, 1),
                "r": float(radius),
            }
            self._obs_counter += 1
            self.obstacles.append(obs)
            self._log("VẬT CẢN", f"Phát hiện/đặt vật cản {obs['id']} tại tọa độ ({obs['x']}, {obs['y']}).", "WARNING")
            return obs

    def clear_obstacles(self):
        with self.lock:
            self.obstacles.clear()
            self._log("VẬT CẢN", "Đã dọn sạch toàn bộ vật cản trên tuyến hành lang Tầng 1.", "INFO")

    # ------------------------------------------------------------------
    # ĐỌC CẢM BIẾN THỰC TẾ HOẶC MÔ PHỎNG VẬT LÝ CHÍNH XÁC
    # ------------------------------------------------------------------
    def _read_sensors(self):
        if self.is_hardware:
            # Luôn đọc cảm biến dò line 3 mắt ở tần số cao 50 Hz (~1ms) để khóa line cực chính xác.
            # KHÔNG đọc siêu âm trong pha đang xoay (TURNING_AT_JUNCTION) và chỉ đọc luân phiên 1 bên mỗi 0.15s
            # để tránh timeout HC-SR04 làm trễ vòng điều khiển (trước đây block 70-100ms gây xoay lố line!).
            now = time.perf_counter()
            in_hw_avoid = self.fsm_state.startswith("HW_AVOID_")
            us_interval = 0.045 if in_hw_avoid else 0.15
            if self.fsm_state not in ("TURNING_AT_JUNCTION", "HW_AVOID_ALIGN_PIVOT") and (now - self.last_us_read_time) >= us_interval:
                if self.fsm_state == "HW_AVOID_PASS":
                    # Trong pha chạy vượt song song: tập trung đọc siêu âm đúng bên phía chai nước ở 22 Hz để không bao giờ trượt chai!
                    if self.hw_avoid_dir < 0:
                        d = self.sonar_hw.read_right_cm()
                        self.last_us_right = d if d is not None else 120.0
                    else:
                        d = self.sonar_hw.read_left_cm()
                        self.last_us_left = d if d is not None else 120.0
                elif self.us_read_left_next:
                    d = self.sonar_hw.read_left_cm()
                    self.last_us_left = d if d is not None else 120.0
                    self.us_read_left_next = False
                else:
                    d = self.sonar_hw.read_right_cm()
                    self.last_us_right = d if d is not None else 120.0
                    self.us_read_left_next = True
                self.last_us_read_time = now
            ls = self.line_hw.read_channels()
            return round(self.last_us_left, 1), round(self.last_us_right, 1), ls

        # MÔ PHỎNG VẬT LÝ:
        # 1. Tính cảm biến siêu âm Trái (-22°) & Phải (+22°) bằng Raycasting tới các vật cản
        dl = self._sim_ultrasonic_ray(self.heading - 20.0)
        dr = self._sim_ultrasonic_ray(self.heading + 20.0)

        # 2. Tính cảm biến dò line 3 mắt TCRT5000 (3 mắt đặt trước mũi robot 12px, cách nhau 7px)
        ls = self._sim_line_sensors()
        return round(dl, 1), round(dr, 1), ls

    def _sim_ultrasonic_ray(self, ray_deg):
        rad = math.radians(ray_deg)
        dx, dy = math.sin(rad), -math.cos(rad)
        min_cm = 120.0

        # Kiểm tra từng vật cản hình tròn
        for obs in self.obstacles:
            fx = obs["x"] - self.x
            fy = obs["y"] - self.y
            proj = fx * dx + fy * dy
            if proj <= 0:
                continue
            perp = abs(fx * (-dy) + fy * dx)
            hit_r = obs["r"] + 12.0  # cộng bán kính mũi cảm biến robot
            if perp < hit_r:
                hit_dist_px = max(2.0, proj - math.sqrt(max(0.0, hit_r * hit_r - perp * perp)))
                dist_cm = hit_dist_px / self.PX_PER_CM
                if dist_cm < min_cm:
                    min_cm = dist_cm

        return min_cm

    def _sim_line_sensors(self):
        """
        Mô phỏng 3 mắt hồng ngoại TCRT5000 (Trái - Giữa - Phải) gắn trước mũi xe:
          - Khi ở trên vạch line: mắt nằm trong bán kính 6.2px tính từ đoạn line trả về 1
          - Khi đi qua nút ngã rẽ (is_junction=True) trong bán kính 11.5px: cả 3 mắt (1-1-1) cùng kích.
        """
        rad = math.radians(self.heading)
        fwd_x, fwd_y = math.sin(rad), -math.cos(rad)
        right_x, right_y = math.cos(rad), math.sin(rad)

        for nid, node in MAP_NODES.items():
            if node["is_junction"] and math.hypot(self.x - node["x"], self.y - node["y"]) <= 11.5:
                return {"left": 1, "center": 1, "right": 1}

        sensor_offsets = {
            "left":   (self.x + fwd_x * 12.0 - right_x * 7.5, self.y + fwd_y * 12.0 - right_y * 7.5),
            "center": (self.x + fwd_x * 12.0,                 self.y + fwd_y * 12.0),
            "right":  (self.x + fwd_x * 12.0 + right_x * 7.5, self.y + fwd_y * 12.0 + right_y * 7.5),
        }

        result = {"left": 0, "center": 0, "right": 0}
        for key, (sx, sy) in sensor_offsets.items():
            for u, v in MAP_EDGES:
                p1, p2 = MAP_NODES[u], MAP_NODES[v]
                d, _, _ = point_to_segment_dist(sx, sy, p1["x"], p1["y"], p2["x"], p2["y"])
                if d <= 6.2:
                    result[key] = 1
                    break
        return result

    # ------------------------------------------------------------------
    # ĐIỀU KHIỂN ĐỘNG CƠ + CẬP NHẬT ODOMETRY THỜI GIAN THỰC
    # ------------------------------------------------------------------
    def _drive_motors(self, cmd, speed, dt):
        spd = max(15, min(100, int(speed)))
        step_px = (spd / 100.0) * self.MAX_SPEED_PX_S * dt
        rot_deg = (spd / 100.0) * self.TURN_RATE_DEG_S * dt

        if self.robot_hw:
            if cmd == "forward": self.robot_hw.forward(spd)
            elif cmd == "turn_left": self.robot_hw.turn_left(spd, diff_ratio=0.35)
            elif cmd == "turn_right": self.robot_hw.turn_right(spd, diff_ratio=0.35)
            elif cmd == "spin_left": self.robot_hw.spin_left(spd)
            elif cmd == "spin_right": self.robot_hw.spin_right(spd)
            elif cmd == "reverse": self.robot_hw.reverse(spd)
            elif cmd == "brake": self.robot_hw.brake()
            else: self.robot_hw.stop()

        # Cập nhật Dead-Reckoning Odometry (chạy cho cả Pi 4 thật lẫn mô phỏng!)
        if cmd == "forward":
            rad = math.radians(self.heading)
            self.x += math.sin(rad) * step_px
            self.y -= math.cos(rad) * step_px
            self.drift_px += step_px * 0.015  # sai số tích lũy nhẹ ~1.5% trước khi khớp ngã rẽ
        elif cmd == "reverse":
            rad = math.radians(self.heading)
            self.x -= math.sin(rad) * step_px * 0.7
            self.y += math.cos(rad) * step_px * 0.7
        elif cmd == "turn_left":
            self.heading = normalize_angle(self.heading - rot_deg * 0.55)
            rad = math.radians(self.heading)
            self.x += math.sin(rad) * step_px * 0.75
            self.y -= math.cos(rad) * step_px * 0.75
        elif cmd == "turn_right":
            self.heading = normalize_angle(self.heading + rot_deg * 0.55)
            rad = math.radians(self.heading)
            self.x += math.sin(rad) * step_px * 0.75
            self.y -= math.cos(rad) * step_px * 0.75
        elif cmd == "spin_left":
            self.heading = normalize_angle(self.heading - rot_deg)
        elif cmd == "spin_right":
            self.heading = normalize_angle(self.heading + rot_deg)

        # Giới hạn biên bản đồ (1200 x 760)
        self.x = max(55.0, min(1145.0, self.x))
        self.y = max(55.0, min(705.0, self.y))

        # Lưu vệt di chuyển thực tế
        if not self.actual_trail or math.hypot(self.x - self.actual_trail[-1][0], self.y - self.actual_trail[-1][1]) >= 4.0:
            self.actual_trail.append([round(self.x, 1), round(self.y, 1)])

        return step_px

    def _stop_motors(self, brake=True, disable=False):
        if self.robot_hw:
            if brake:
                self.robot_hw.brake()
            else:
                self.robot_hw.stop()
            if disable:
                self.robot_hw.disable()

    # ------------------------------------------------------------------
    # VÒNG LẶP ĐIỀU KHIỂN 50 Hz (STATE MACHINE - PHẢN HỒI 20ms CỰC NHẠY)
    # ------------------------------------------------------------------
    def _control_loop(self):
        dt = 0.02
        while not self._stop_event.is_set():
            t0 = time.perf_counter()
            with self.lock:
                if self.enabled:
                    self._step_fsm(dt)
                else:
                    # Vẫn cập nhật cảm biến khi đang đứng yên
                    dl, dr, ls = self._read_sensors()
                    self._sync_state_locked(dl, dr, ls)
            elapsed = time.perf_counter() - t0
            time.sleep(max(0.002, dt - elapsed))

    def _step_fsm(self, dt):
        dl, dr, ls = self._read_sensors()
        L, C, R = ls["left"], ls["center"], ls["right"]
        min_d = min(dl, dr)
        speed = int(self.robot_state.get("speed", self.speed))
        self.speed = max(15, min(100, speed))

        # Xác định nút mục tiêu hiện tại trên lộ trình
        if not self.path_nodes or self.path_idx >= len(self.path_nodes):
            self._finish_arrival(dl, dr, ls)
            return

        goal_nid = self.path_nodes[self.path_idx]
        goal_pt = MAP_NODES[goal_nid]
        dist_to_goal = math.hypot(goal_pt["x"] - self.x, goal_pt["y"] - self.y)

        # ==============================================================
        # TRẠNG THÁI 1: XOAY TẠI NGÃ RẼ ĐỂ BẮT NHÁNH LINE MỚI (KHÔNG XOAY VÒNG)
        # ==============================================================
        if self.fsm_state == "TURNING_AT_JUNCTION":
            diff = shortest_angle_diff(self.heading, self.turn_target_heading)
            self.turn_elapsed += dt

            if self.is_hardware:
                # Phần cứng thật (xoay 3 cấp tốc độ: 25% -> 21% -> 18% để khóa chính xác tâm line):
                # 1) Nhích nhẹ 0.14s đưa tâm xe vào đúng ngã rẽ (bỏ qua nếu quay 180° hoặc vừa bắt góc L bằng hết vạch)
                step_fwd_s = 0.0 if (self.turn_angle_abs >= 140.0 or self.turn_skip_step_fwd) else 0.14
                pivot_t = self.turn_elapsed - step_fwd_s
                min_pivot_s = 0.45 if self.turn_angle_abs < 140.0 else 1.05
                max_pivot_s = 1.60 if self.turn_angle_abs < 140.0 else 2.80

                if pivot_t < 0.0:
                    self._drive_motors("forward", self.speed, dt)
                else:
                    if C == 0:
                        self.turn_left_old_line = True

                    # Khóa chính xác tâm line (0, 1, 0) trước; nếu quá min_pivot_s + 0.20s thì chấp nhận C == 1
                    exact_center = (L == 0 and C == 1 and R == 0)
                    caught_new_line = (
                        pivot_t >= min_pivot_s
                        and self.turn_left_old_line
                        and (exact_center or (C == 1 and pivot_t >= min_pivot_s + 0.20))
                    )
                    if caught_new_line or pivot_t >= max_pivot_s:
                        # Bù siêu nhẹ 25ms ở tốc độ 18% (~2-3 độ) rồi phanh cứng đúng tâm line
                        if caught_new_line:
                            if diff < 0:
                                self._drive_motors("spin_left", 18, dt)
                            else:
                                self._drive_motors("spin_right", 18, dt)
                            time.sleep(0.025)
                        self.heading = self.turn_target_heading
                        self.line_ref_heading = self.turn_target_heading
                        self.waiting_leave_junction = False
                        self.all_black_ticks = 0
                        self.corner_l_ticks = 0
                        self.no_line_ticks = 0
                        self.segment_start_time = time.time()
                        self._stop_motors(brake=True)
                        time.sleep(0.08)  # Phanh hãm quán tính giúp xe dừng chết đúng tâm line
                        if self.post_arrival_turn:
                            self.post_arrival_turn = False
                            self.face_home_after = False
                            self.enabled = False
                            self.fsm_state = "ARRIVED"
                            self._log("VỊ TRÍ BAN ĐẦU", "Bé Robi đã quay 180° đứng đúng vị trí Điểm chính, sẵn sàng cho đơn mới!", "SUCCESS")
                        else:
                            self.fsm_state = "FOLLOW_LINE"
                            self._log(
                                "CĂN LINE SAU RẼ",
                                f"Đã xoay xong & {'khóa đúng tâm line (C=0)' if caught_new_line else 'hết góc xoay an toàn'} → Chuyển bám line.",
                                "SUCCESS",
                            )
                    else:
                        # Giảm tốc độ xoay theo 3 mức để khóa line cực chuẩn, không bị lố đà
                        leading_eye_hit = (diff < 0 and L == 1) or (diff > 0 and R == 1)
                        if pivot_t >= min_pivot_s and leading_eye_hit:
                            spin_spd = 18  # Mắt mép vừa chạm vạch mới -> rà cực chậm để mắt giữa C bắt chính xác
                        elif pivot_t >= min_pivot_s:
                            spin_spd = 21  # Đang dò vạch mới -> xoay chậm
                        else:
                            spin_spd = 25  # Giai đoạn xoay ban đầu êm hơn (giảm từ 32 -> 25)

                        if diff < 0:
                            self._drive_motors("spin_left", spin_spd, dt)
                        else:
                            self._drive_motors("spin_right", spin_spd, dt)
            else:
                # Mô phỏng PC: xoay mượt theo góc heading
                if abs(diff) <= 4.0:
                    self.heading = self.turn_target_heading
                    self.line_ref_heading = self.turn_target_heading
                    self.segment_start_time = time.time()
                    if self.post_arrival_turn:
                        self.post_arrival_turn = False
                        self.face_home_after = False
                        self.enabled = False
                        self.fsm_state = "ARRIVED"
                        self._stop_motors(brake=True)
                        self._log("VỊ TRÍ BAN ĐẦU", "Bé Robi đã quay 180° đứng đúng vị trí Điểm chính, sẵn sàng cho đơn mới!", "SUCCESS")
                    else:
                        self.fsm_state = "FOLLOW_LINE"
                        self._drive_motors("forward", self.speed * 0.7, dt)
                elif diff < 0:
                    self._drive_motors("spin_left", 38, dt)
                else:
                    self._drive_motors("spin_right", 38, dt)

        # ==============================================================
        # TRẠNG THÁI 2: BÁM VẠCH LINE 3 KÊNH + QUÉT CHAI NƯỚC / VẬT CẢN + NGÃ RẼ
        # ==============================================================
        elif self.fsm_state == "FOLLOW_LINE":
            # A0. Phần cứng thật: dùng Camera TFLite nhận diện chai nước phía trước để kích hoạt né hình thang 7 pha
            if self.is_hardware and self.camera_provider is not None:
                now_m = time.monotonic()
                cam_st = self.camera_provider.get_bottle_state()
                if now_m >= self.hw_avoid_cooldown_until and cam_st.get("too_close"):
                    self._stop_motors(brake=True)
                    self.fsm_state = "HW_AVOID_CHECK"
                    self.hw_avoid_start = now_m
                    self._log("NÉ CHAI NƯỚC", "Phát hiện chai nước phía trước → Kiểm tra hai bên để né.", "WARNING")
                    self._sync_state_locked(dl, dr, ls)
                    return

            # A1. Chế độ mô phỏng PC: phát hiện vật cản bằng siêu âm mô phỏng
            if (not self.is_hardware) and min_d < self.AVOID_TRIGGER_CM and dist_to_goal > 22.0:
                self.avoid_side = -1 if dl > dr else 1  # Bên nào thoáng hơn thì né sang bên đó
                self.line_ref_heading = normalize_angle(
                    math.degrees(math.atan2(goal_pt["x"] - self.x, -(goal_pt["y"] - self.y)))
                )
                self.line_ref_start = (self.x, self.y)
                self.line_ref_end = (goal_pt["x"], goal_pt["y"])
                self.avoid_target_heading = normalize_angle(self.line_ref_heading + self.avoid_side * 52.0)
                self.avoid_phase_dist = 0.0
                self.avoid_lateral_offset = 0.0
                self.fsm_state = "AVOID_TURN_OUT"
                side_txt = "Phải" if self.avoid_side > 0 else "Trái"
                self._log(
                    "NÉ VẬT CẢN",
                    f"Phát hiện vật cản cách {min_d:.1f} cm (L:{dl} | R:{dr}) → Đánh lái né sang {side_txt}.",
                    "WARNING",
                )
                self._sync_state_locked(dl, dr, ls)
                return

            # B. Nhận diện Ngã rẽ 1 (J_MID - ngã ba chữ T: dùng 1-1-1) & Ngã rẽ 2 (J_LEFT - góc cua vuông 90° chữ L)
            now = time.time()
            is_all_black = (L == 1 and C == 1 and R == 1)
            is_final_goal = (self.path_idx >= len(self.path_nodes) - 1)

            if is_all_black:
                self.all_black_ticks += 1
            else:
                self.all_black_ticks = 0
                self.waiting_leave_junction = False  # Đã rời khỏi vạch (1-1-1) cũ -> sẵn sàng bắt ngã rẽ tiếp theo

            # Riêng Ngã rẽ 2 (J_LEFT) là góc cua vuông 90° chữ L (đường thẳng kết thúc hẳn tại góc cua):
            # KHÔNG dùng (1,1,0)/(1,0,0)/(0,1,1)/(0,0,1) để kích hoạt vì dễ bị hiểu nhầm khi xe hơi lệch trên đường thẳng!
            # Chỉ kích hoạt góc chữ L khi cả 3 mắt hết thấy vạch đen (0,0,0) liên tục 0.18s (9 chu kỳ) sau khi đã chạy ít nhất 1.2s.
            l_corner_hit = False
            if self.is_hardware and goal_nid == "J_LEFT" and not is_final_goal and (now - self.segment_start_time) > 1.2:
                if (L, C, R) == (0, 0, 0):
                    self.corner_l_ticks += 1
                else:
                    self.corner_l_ticks = 0
                if self.corner_l_ticks >= 9 and (now - self.last_junction_time) > 1.2:
                    l_corner_hit = True
            else:
                self.corner_l_ticks = 0

            # Trên phần cứng thật (50 Hz): cần 4 chu kỳ liên tiếp (80ms) cho ngã rẽ (1-1-1), 7 chu kỳ (140ms) cho vạch dừng điểm đích
            req_ticks = (7 if is_final_goal else 4) if self.is_hardware else 1
            full1_trigger = (
                is_all_black
                and not self.waiting_leave_junction
                and self.all_black_ticks >= req_ticks
                and (now - self.last_junction_time) > 1.2
                and (self.is_hardware or dist_to_goal <= 28.0)
            )

            if dist_to_goal <= 12.0 or full1_trigger or l_corner_hit:
                # KHỚP LẠI TỌA ĐỘ CHUẨN CỦA NGÃ RẼ 1 / NGÃ RẼ 2 HOẶC ĐIỂM ĐÍCH LÊN BẢN ĐỒ 2D!
                snap_err = round(math.hypot(goal_pt["x"] - self.x, goal_pt["y"] - self.y), 1)
                self.x = goal_pt["x"]
                self.y = goal_pt["y"]
                self.current_node = goal_nid
                self.last_junction_id = goal_nid
                self.last_junction_time = now
                self.all_black_ticks = 0
                self.corner_l_ticks = 0
                self.no_line_ticks = 0
                self.waiting_leave_junction = True
                self.segment_start_time = now
                self.drift_px = 0.0
                self.last_snap_info = {
                    "node": goal_nid,
                    "label": goal_pt["label"],
                    "x": goal_pt["x"],
                    "y": goal_pt["y"],
                    "corrected_px": snap_err,
                    "time": time.strftime("%H:%M:%S"),
                    "ts": now,
                }

                # Kiểm tra đã tới điểm cuối cùng của lộ trình chưa
                if is_final_goal:
                    self._finish_arrival(dl, dr, ls)
                    return

                # Chuyển sang nút tiếp theo trên lộ trình (tự phân biệt Ngã rẽ 1 vs Ngã rẽ 2 theo path_nodes)
                self.path_idx += 1
                next_nid = self.path_nodes[self.path_idx]
                new_heading = edge_heading(goal_nid, next_nid)
                turn_diff = shortest_angle_diff(self.heading, new_heading)

                j_no = goal_pt.get("junction_no")
                j_tag = f"NGÃ RẼ {j_no}" if j_no else "NGÃ RẼ"

                if abs(turn_diff) > 25.0:
                    turn_txt = "Rẽ Phải 90°" if turn_diff > 0 else "Rẽ Trái 90°"
                    if abs(turn_diff) > 150:
                        turn_txt = "Quay đầu 180°"
                    self._log(
                        j_tag,
                        f"Full (1-1-1) tại {goal_pt['label']} → {turn_txt} hướng tới {MAP_NODES[next_nid]['label']}.",
                        "SUCCESS",
                    )
                    self.turn_target_heading = new_heading
                    self.turn_angle_abs = abs(turn_diff)
                    self.turn_elapsed = 0.0
                    self.turn_left_old_line = False
                    self.turn_skip_step_fwd = bool(l_corner_hit)
                    self.fsm_state = "TURNING_AT_JUNCTION"
                else:
                    self._log(
                        j_tag,
                        f"Full (1-1-1) tại {goal_pt['label']} → Đi thẳng qua tới {MAP_NODES[next_nid]['label']}.",
                        "INFO",
                    )
                    self.heading = new_heading
                    self.line_ref_heading = new_heading
                    self._drive_motors("forward", self.speed, dt)

                self._sync_state_locked(dl, dr, ls)
                return

            # C. Luật điều khiển bám vạch line 3 kênh TCRT5000
            if (L, C, R) == (0, 1, 0):
                self.no_line_ticks = 0
                # Căn chỉnh nhẹ heading theo hướng đường thẳng về nút tiếp theo (ổn định mượt)
                desired = normalize_angle(math.degrees(math.atan2(goal_pt["x"] - self.x, -(goal_pt["y"] - self.y))))
                err = shortest_angle_diff(self.heading, desired)
                if abs(err) < 20.0:
                    self.heading = normalize_angle(self.heading + err * 0.25)
                self._drive_motors("forward", self.speed, dt)
            elif (L == 1 and R == 0):
                self.no_line_ticks = 0
                self._drive_motors("turn_left", self.speed * 0.85, dt)
            elif (R == 1 and L == 0):
                self.no_line_ticks = 0
                self._drive_motors("turn_right", self.speed * 0.85, dt)
            elif (L, C, R) == (1, 1, 1):
                self.no_line_ticks = 0
                # Đang đi qua giữa vạch ngã rẽ (vừa mới khớp xong) -> tiến thẳng qua
                self._drive_motors("forward", self.speed * 0.85, dt)
            else:
                # (0, 0, 0) - Cả 3 mắt không thấy vạch đen (hết line / cuối đường):
                self.no_line_ticks += 1
                if self.is_hardware:
                    # Giữ tiến nhẹ tối đa 0.30s (15 chu kỳ ở 50 Hz) chống lọt khe; quá 0.30s coi như HẾT ĐƯỜNG -> DỪNG!
                    if self.no_line_ticks >= 15 and (time.time() - self.segment_start_time) > 0.8:
                        if is_final_goal:
                            self.x = goal_pt["x"]
                            self.y = goal_pt["y"]
                            self.current_node = goal_nid
                            self.no_line_ticks = 0
                            self._finish_arrival(dl, dr, ls)
                            return
                        else:
                            self._stop_motors(brake=True)
                    else:
                        self._drive_motors("forward", self.speed * 0.65, dt)
                else:
                    # Mô phỏng PC: tự căn hướng về nút mục tiêu
                    desired = normalize_angle(math.degrees(math.atan2(goal_pt["x"] - self.x, -(goal_pt["y"] - self.y))))
                    err = shortest_angle_diff(self.heading, desired)
                    if err < -6:
                        self._drive_motors("turn_left", self.speed * 0.75, dt)
                    elif err > 6:
                        self._drive_motors("turn_right", self.speed * 0.75, dt)
                    else:
                        self._drive_motors("forward", self.speed * 0.75, dt)

        # ==============================================================
        # TRẠNG THÁI 3A: NÉ VẬT CẢN - XOAY TÁCH KHỎI VẠCH LINE
        # ==============================================================
        elif self.fsm_state == "AVOID_TURN_OUT":
            diff = shortest_angle_diff(self.heading, self.avoid_target_heading)
            if abs(diff) <= 6.0:
                self.heading = self.avoid_target_heading
                self.avoid_phase_dist = 0.0
                self.fsm_state = "AVOID_PASS_SIDE"
            elif diff < 0:
                self._drive_motors("spin_left", 30, dt)
            else:
                self._drive_motors("spin_right", 30, dt)

        # ==============================================================
        # TRẠNG THÁI 3B: NÉ VẬT CẢN - VÒNG QUA BÊN HÔNG VẬT CẢN
        # ==============================================================
        elif self.fsm_state == "AVOID_PASS_SIDE":
            # Giai đoạn 1: tách ngang ra khoảng ~32px (đủ vượt bán kính vật cản 15px + biên an toàn)
            if self.avoid_phase_dist < 32.0:
                step = self._drive_motors("forward", self.speed * 0.85, dt)
                self.avoid_phase_dist += step
            # Giai đoạn 2: xoay song song lại với line_ref_heading
            elif self.avoid_phase_dist < 40.0 and abs(shortest_angle_diff(self.heading, self.line_ref_heading)) > 6.5:
                diff = shortest_angle_diff(self.heading, self.line_ref_heading)
                if diff < 0:
                    self._drive_motors("spin_left", 30, dt)
                else:
                    self._drive_motors("spin_right", 30, dt)
            # Giai đoạn 3: tiến song song vượt qua thân vật cản (~34px, tự mở rộng nếu siêu âm vẫn thấy vật cản)
            elif self.avoid_phase_dist < 74.0 or min_d < self.AVOID_TRIGGER_CM:
                if self.avoid_phase_dist < 40.0:
                    self.heading = self.line_ref_heading
                    self.avoid_phase_dist = 40.0
                step = self._drive_motors("forward", self.speed * 0.85, dt)
                self.avoid_phase_dist += step
                if self.avoid_phase_dist > 110.0:
                    break_to_back = True
                else:
                    break_to_back = False
                if break_to_back:
                    self.avoid_target_heading = normalize_angle(self.line_ref_heading - self.avoid_side * 46.0)
                    self.fsm_state = "AVOID_TURN_BACK"
            else:
                # Đã vượt qua vật cản -> Tính toán góc xoay ngược về vạch line!
                self.avoid_target_heading = normalize_angle(self.line_ref_heading - self.avoid_side * 46.0)
                self.fsm_state = "AVOID_TURN_BACK"
                self._log(
                    "TÍNH TOÁN QUAY LẠI LINE",
                    f"Đã vượt an toàn qua vật cản → Tính góc quay lại {self.avoid_target_heading:.0f}° để nhập lại vạch line.",
                    "INFO",
                )

        # ==============================================================
        # TRẠNG THÁI 3C: XOAY NGƯỢC HƯỚNG VỀ PHÍA VẠCH LINE
        # ==============================================================
        elif self.fsm_state == "AVOID_TURN_BACK":
            diff = shortest_angle_diff(self.heading, self.avoid_target_heading)
            if abs(diff) <= 6.0:
                self.heading = self.avoid_target_heading
                self.rejoin_timer = 0.0
                self.fsm_state = "REJOIN_SEARCH"
            elif diff < 0:
                self._drive_motors("spin_left", 30, dt)
            else:
                self._drive_motors("spin_right", 30, dt)

        # ==============================================================
        # TRẠNG THÁI 3D: TIẾN CHẬM DÒ TÌM & BẮT LẠI VẠCH LINE
        # ==============================================================
        elif self.fsm_state == "REJOIN_SEARCH":
            self.rejoin_timer += dt
            # Nếu bất kỳ mắt dò line nào bắt lại được vạch đen -> Căn chỉnh hướng về line!
            if L == 1 or C == 1 or R == 1:
                self.fsm_state = "REJOIN_ALIGN"
                self._log(
                    "BẮT LẠI LINE",
                    f"Cảm biến TCRT5000 ({L}-{C}-{R}) đã bắt lại vạch line! Đang căn chỉnh hướng tiếp tục hành trình.",
                    "SUCCESS",
                )
            elif self.rejoin_timer > 2.8:
                # Timeout bảo vệ: nếu vượt quá line, tự căn hướng về goal_pt
                desired = normalize_angle(math.degrees(math.atan2(goal_pt["x"] - self.x, -(goal_pt["y"] - self.y))))
                self.heading = desired
                self.fsm_state = "FOLLOW_LINE"
            else:
                self._drive_motors("forward", self.speed * 0.75, dt)

        # ==============================================================
        # TRẠNG THÁI 3E: CĂN CHỈNH HƯỚNG SONG SONG LẠI VỚI VẠCH LINE
        # ==============================================================
        elif self.fsm_state == "REJOIN_ALIGN":
            diff = shortest_angle_diff(self.heading, self.line_ref_heading)
            if abs(diff) <= 7.0:
                self.heading = self.line_ref_heading
                self.fsm_state = "FOLLOW_LINE"
            elif diff < 0:
                self._drive_motors("spin_left", 30, dt)
            else:
                self._drive_motors("spin_right", 30, dt)

        # ==============================================================
        # TRẠNG THÁI 4: CHU TRÌNH NÉ CHAI NƯỚC 7 PHA HÌNH THANG (PHẦN CỨNG THẬT)
        # ==============================================================
        elif self.fsm_state == "HW_AVOID_CHECK":
            now_m = time.monotonic()
            self._stop_motors(brake=True)
            if (now_m - self.hw_avoid_start) >= 0.12:
                # Đo trung vị 3 mẫu tươi của cả 2 bên Trái/Phải trong lúc xe đứng yên (không dùng giá trị cũ!)
                if self.sonar_hw and hasattr(self.sonar_hw, "read_filtered_both_cm"):
                    fl, fr = self.sonar_hw.read_filtered_both_cm(samples=3, sample_delay=0.02)
                    d_left = float(fl) if fl is not None else 200.0
                    d_right = float(fr) if fr is not None else 200.0
                    self.last_us_left = min(120.0, d_left)
                    self.last_us_right = min(120.0, d_right)
                else:
                    d_left = float(dl) if dl is not None else 200.0
                    d_right = float(dr) if dr is not None else 200.0

                left_clear = d_left >= self.HW_SIDE_CLEAR_CM
                right_clear = d_right >= self.HW_SIDE_CLEAR_CM

                if not left_clear and not right_clear:
                    self.fsm_state = "HW_AVOID_BLOCKED"
                    self.hw_avoid_start = time.monotonic()
                else:
                    cam_st = self.camera_provider.get_bottle_state() if self.camera_provider else {}
                    bottle_cx = float(cam_st.get("bottle_cx", 0.5))
                    if left_clear and not right_clear:
                        self.hw_avoid_dir = -1
                    elif right_clear and not left_clear:
                        self.hw_avoid_dir = 1
                    elif abs(d_left - d_right) > 15.0:
                        self.hw_avoid_dir = -1 if d_left > d_right else 1
                    else:
                        self.hw_avoid_dir = -1 if bottle_cx >= 0.5 else 1

                    self.hw_leave_turn_t = self.HW_LEAVE_TURN_T
                    self.hw_straighten_dir = -self.hw_avoid_dir
                    self.hw_straighten_dur = self.HW_LEAVE_TURN_T * self.HW_STRAIGHTEN_RATIO
                    self.hw_return_aborts = 0
                    self.hw_saw_beside = False
                    self.hw_cleared_at = None
                    self.fsm_state = "HW_AVOID_LEAVE_TURN"
                    self.hw_avoid_start = time.monotonic()
                    if self.camera_provider is not None:
                        self.camera_provider.reset_bottle_confirmation()
                    sl, sr = self._hw_turn_lr(self.hw_avoid_dir)
                    self._drive_lr_pct(sl, sr)
                    side_txt = "trái" if self.hw_avoid_dir < 0 else "phải"
                    self._log("NÉ CHAI NƯỚC", f"Đánh lái xoay tại chỗ né chai sang bên {side_txt}.", "INFO")

        elif self.fsm_state == "HW_AVOID_BLOCKED":
            now_m = time.monotonic()
            self._stop_motors(brake=True)
            if (now_m - self.hw_avoid_start) >= 0.5:
                cam_st = self.camera_provider.get_bottle_state() if self.camera_provider else {}
                if not cam_st.get("bottle_found") and cam_st.get("confirm_count", 0) == 0:
                    self.fsm_state = "FOLLOW_LINE"
                else:
                    self.fsm_state = "HW_AVOID_CHECK"
                    self.hw_avoid_start = now_m

        elif self.fsm_state == "HW_AVOID_LEAVE_TURN":
            # Xoay tại chỗ góc cố định đối xứng (~50°) để sau khi trả lái chắc chắn song song line
            now_m = time.monotonic()
            if (now_m - self.hw_avoid_start) >= self.HW_LEAVE_TURN_T:
                self.hw_leave_turn_t = self.HW_LEAVE_TURN_T
                self.fsm_state = "HW_AVOID_LEAVE_FWD"
                self.hw_avoid_start = now_m
                self._drive_lr_pct(self.HW_AVOID_SPEED, self.HW_AVOID_SPEED)
            else:
                sl, sr = self._hw_turn_lr(self.hw_avoid_dir)
                self._drive_lr_pct(sl, sr)

        elif self.fsm_state == "HW_AVOID_LEAVE_FWD":
            now_m = time.monotonic()
            elapsed = now_m - self.hw_avoid_start
            side_d = dl if self.hw_avoid_dir < 0 else dr
            side_blocked = (side_d is not None and side_d <= self.HW_SIDE_DANGER_CM)
            if side_blocked or elapsed >= self.HW_LEAVE_FWD_T:
                self.hw_straighten_dir = -self.hw_avoid_dir
                self.hw_straighten_dur = self.hw_leave_turn_t * self.HW_STRAIGHTEN_RATIO
                self.fsm_state = "HW_AVOID_STRAIGHTEN"
                self.hw_avoid_start = now_m
                sl, sr = self._hw_turn_lr(self.hw_straighten_dir)
                self._drive_lr_pct(sl, sr)
            else:
                self._drive_lr_pct(self.HW_AVOID_SPEED, self.HW_AVOID_SPEED)

        elif self.fsm_state == "HW_AVOID_STRAIGHTEN":
            now_m = time.monotonic()
            if (now_m - self.hw_avoid_start) >= self.hw_straighten_dur:
                self.fsm_state = "HW_AVOID_PASS"
                self.hw_avoid_start = now_m
                self.hw_saw_beside = False
                self.hw_cleared_at = None
                self._drive_lr_pct(self.HW_AVOID_SPEED, self.HW_AVOID_SPEED)
            else:
                sl, sr = self._hw_turn_lr(self.hw_straighten_dir)
                self._drive_lr_pct(sl, sr)

        elif self.fsm_state == "HW_AVOID_PASS":
            now_m = time.monotonic()
            elapsed = now_m - self.hw_avoid_start
            self._drive_lr_pct(self.HW_AVOID_SPEED, self.HW_AVOID_SPEED)
            bottle_side_d = dr if self.hw_avoid_dir < 0 else dl
            still_beside = (bottle_side_d is not None and bottle_side_d <= self.HW_BOTTLE_BESIDE_CM)
            if still_beside:
                self.hw_saw_beside = True
                self.hw_cleared_at = None
            elif self.hw_saw_beside and self.hw_cleared_at is None:
                self.hw_cleared_at = now_m

            if self.hw_saw_beside:
                # Đã thấy chai đi ngang qua siêu âm hông -> chờ hết chai + cộng thêm đoạn thoát đuôi HW_TAIL_CLEAR_T
                ready_to_return = (
                    elapsed >= self.HW_MIN_PASS_T
                    and not still_beside
                    and self.hw_cleared_at is not None
                    and (now_m - self.hw_cleared_at) >= self.HW_TAIL_CLEAR_T
                )
            else:
                # Nếu siêu âm hông chưa bắt trúng thân chai -> đi thẳng đủ dài HW_MIN_PASS_NO_SONAR_T để chắc chắn vượt qua hẳn
                ready_to_return = elapsed >= self.HW_MIN_PASS_NO_SONAR_T

            if elapsed >= self.HW_MAX_PASS_T or ready_to_return:
                self.fsm_state = "HW_AVOID_RETURN_TURN"
                self.hw_avoid_start = now_m
                sl, sr = self._hw_turn_lr(-self.hw_avoid_dir)
                self._drive_lr_pct(sl, sr)

        elif self.fsm_state == "HW_AVOID_RETURN_TURN":
            now_m = time.monotonic()
            elapsed = now_m - self.hw_avoid_start
            if C == 1 and elapsed >= 0.18:
                self.fsm_state = "HW_AVOID_ALIGN_STEP"
                self.hw_avoid_start = now_m
                self._drive_lr_pct(self.HW_AVOID_SEARCH_SPEED, self.HW_AVOID_SEARCH_SPEED)
            elif elapsed >= self.HW_RETURN_TURN_T:
                self.fsm_state = "HW_AVOID_RETURN_SEARCH"
                self.hw_avoid_start = now_m
                self._drive_lr_pct(self.HW_AVOID_SEARCH_SPEED, self.HW_AVOID_SEARCH_SPEED)
            else:
                sl, sr = self._hw_turn_lr(-self.hw_avoid_dir)
                self._drive_lr_pct(sl, sr)

        elif self.fsm_state == "HW_AVOID_RETURN_SEARCH":
            now_m = time.monotonic()
            elapsed = now_m - self.hw_avoid_start
            if C == 1:
                self.fsm_state = "HW_AVOID_ALIGN_STEP"
                self.hw_avoid_start = now_m
                self._drive_lr_pct(self.HW_AVOID_SEARCH_SPEED, self.HW_AVOID_SEARCH_SPEED)
            elif elapsed < self.HW_MAX_RETURN_SEARCH_T:
                self._drive_lr_pct(self.HW_AVOID_SEARCH_SPEED, self.HW_AVOID_SEARCH_SPEED)
            else:
                self._stop_motors(brake=True)
                self.fsm_state = "FOLLOW_LINE"
                self.hw_avoid_cooldown_until = now_m + self.HW_AVOID_COOLDOWN_T
                self.all_black_ticks = 0
                self.no_line_ticks = 0
                if self.camera_provider is not None:
                    self.camera_provider.reset_bottle_confirmation()

        elif self.fsm_state == "HW_AVOID_ALIGN_STEP":
            now_m = time.monotonic()
            if (now_m - self.hw_avoid_start) >= self.HW_ALIGN_STEP_FWD_T:
                self.fsm_state = "HW_AVOID_ALIGN_PIVOT"
                self.hw_avoid_start = now_m
                sl, sr = self._hw_turn_lr(self.hw_avoid_dir, outer=self.HW_ALIGN_PIVOT_SPEED, inner=-self.HW_ALIGN_PIVOT_SPEED)
                self._drive_lr_pct(sl, sr)
            else:
                self._drive_lr_pct(self.HW_AVOID_SEARCH_SPEED, self.HW_AVOID_SEARCH_SPEED)

        elif self.fsm_state == "HW_AVOID_ALIGN_PIVOT":
            now_m = time.monotonic()
            elapsed = now_m - self.hw_avoid_start
            if elapsed >= self.HW_MAX_ALIGN_PIVOT_T or (elapsed >= self.HW_MIN_ALIGN_PIVOT_T and C == 1):
                self.hw_avoid_count += 1
                self.fsm_state = "FOLLOW_LINE"
                self.hw_avoid_cooldown_until = now_m + self.HW_AVOID_COOLDOWN_T
                self.all_black_ticks = 0
                self.no_line_ticks = 0
                if self.camera_provider is not None:
                    self.camera_provider.reset_bottle_confirmation()
                self._log("NÉ CHAI NƯỚC", "Đã né chai nước an toàn và quay lại vạch line.", "SUCCESS")
            else:
                sl, sr = self._hw_turn_lr(self.hw_avoid_dir, outer=self.HW_ALIGN_PIVOT_SPEED, inner=-self.HW_ALIGN_PIVOT_SPEED)
                self._drive_lr_pct(sl, sr)

        self._sync_state_locked(dl, dr, ls)

    def _finish_arrival(self, dl, dr, ls):
        self._stop_motors(brake=True)
        arrived_target = self.target_name or MAP_NODES[self.current_node]["label"]
        self._log("HOÀN THÀNH", f"Bé Robi đã bám line an toàn tới đích: {arrived_target}!", "SUCCESS")

        # Nếu vừa tự động quay về Điểm chính sau khi giao xong -> xoay 180° đứng đúng tư thế ban đầu (270°)
        if self.face_home_after and self.current_node == "MAIN":
            diff_home = shortest_angle_diff(self.heading, 270.0)
            if abs(diff_home) > 25.0:
                self.post_arrival_turn = True
                self.turn_target_heading = 270.0
                self.turn_angle_abs = abs(diff_home)
                self.turn_elapsed = 0.0
                self.turn_left_old_line = False
                self.turn_skip_step_fwd = False
                self.fsm_state = "TURNING_AT_JUNCTION"
                self._sync_state_locked(dl, dr, ls)
                return
            self.face_home_after = False
            self.enabled = False
            self.fsm_state = "ARRIVED"
            self._sync_state_locked(dl, dr, ls)
            return

        if self.patrol_mode:
            # Chuyển sang điểm tuần tra tiếp theo
            self.patrol_idx = (self.patrol_idx + 1) % len(self.patrol_stops)
            next_target = self.patrol_stops[self.patrol_idx]
            self.fsm_state = "ARRIVED"
            self._sync_state_locked(dl, dr, ls)
            # Khởi động điểm tiếp theo sau một nhịp ngắn
            threading.Timer(1.2, self._continue_patrol, args=(next_target,)).start()
            return

        self.enabled = False
        self.fsm_state = "ARRIVED"
        if self.camera_provider is not None:
            try:
                self.camera_provider.set_nav_active(False)
            except Exception:
                pass
        self._sync_state_locked(dl, dr, ls)

    def _continue_patrol(self, next_target):
        with self.lock:
            if not self.patrol_mode:
                return
        self.start_navigation(next_target, patrol=True)

    # ------------------------------------------------------------------
    # ĐỒNG BỘ DỮ LIỆU THỜI GIAN THỰC SANG robot_state
    # ------------------------------------------------------------------
    def _sync_state_locked(self, dl, dr, ls):
        min_d = round(min(dl, dr), 1)
        self.robot_state["map_x"] = round(self.x, 1)
        self.robot_state["map_y"] = round(self.y, 1)
        self.robot_state["heading"] = round(self.heading, 1)
        self.robot_state["ultrasonic_left_cm"] = dl
        self.robot_state["ultrasonic_right_cm"] = dr
        self.robot_state["obstacle_cm"] = min_d
        self.robot_state["obstacle_status"] = (
            "Nguy hiểm" if min_d < self.DANGER_STOP_CM
            else ("Né vật cản" if min_d < self.AVOID_TRIGGER_CM else "An toàn")
        )
        self.robot_state["line_sensor"] = ls
        self.robot_state["auto_mode"] = self.enabled
        self.robot_state["patrol_mode"] = self.patrol_mode
        self.robot_state["nav_state"] = self.fsm_state
        self.robot_state["nav_state_label"] = self.STATE_LABELS.get(self.fsm_state, self.fsm_state)
        self.robot_state["target_store"] = self.target_name
        self.robot_state["active_path_nodes"] = list(self.path_nodes[self.path_idx:]) if self.enabled else []
        self.robot_state["active_path_coords"] = [
            [MAP_NODES[n]["x"], MAP_NODES[n]["y"]] for n in self.path_nodes[self.path_idx:]
        ] if self.enabled else []
        self.robot_state["actual_trail"] = list(self.actual_trail)
        self.robot_state["obstacles"] = list(self.obstacles)
        self.robot_state["last_snap"] = self.last_snap_info
        self.robot_state["drift_px"] = round(self.drift_px, 1)

        if self.enabled:
            self.robot_state["direction"] = self.STATE_LABELS.get(self.fsm_state, "Đang tự hành")
            self.robot_state["status_text"] = f"Tự hành → {self.target_name}"
        elif self.fsm_state == "ARRIVED":
            self.robot_state["direction"] = f"Đã đến {self.target_name}"
            self.robot_state["status_text"] = "Đã hoàn thành lộ trình"
        elif self.fsm_state == "EMERGENCY_STOP":
            self.robot_state["direction"] = "DỪNG KHẨN CẤP"
            self.robot_state["status_text"] = "Đã dừng khẩn cấp"

        # Cập nhật nhãn khu vực hiện tại
        nid, dist = find_nearest_node(self.x, self.y)
        if dist < 45.0:
            self.robot_state["current_location"] = MAP_NODES[nid]["label"]
        else:
            self.robot_state["current_location"] = "Đang trên tuyến line"

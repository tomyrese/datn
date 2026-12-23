"""
Điều khiển màn hình OLED 1.3" SH1106/SSD1306 (128x64, I2C 0x3C) cho Bé Robi:
  - Khi rảnh (IDLE): Hiển thị mã QR (nền trắng, mã đen chuẩn dễ quét) để khách quét truy cập website.
  - Khi đang giao hàng / dẫn đường / né chai nước: Ẩn mã QR, hiển thị rõ công việc đang làm
    để tránh người dùng quét gửi lệnh mới chồng chéo khi robot đang bận.
"""

import os
import socket
import threading
import time
import unicodedata


def strip_vi(text):
    """Chuyển tiếng Việt có dấu sang không dấu để hiển thị sắc nét trên font bitmap OLED."""
    s = str(text or "")
    s = s.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", s)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def station_ascii(name):
    mapping = {
        "Điểm chính": "Quay Le tan",
        "Điểm phụ 1": "Katinat",
        "Điểm phụ 2": "KFC",
        "Quầy Lễ tân": "Quay Le tan",
        "Ngã rẽ 1": "Dang di chuyen",
        "Ngã rẽ 2": "Dang di chuyen",
    }
    raw = str(name or "").strip()
    return mapping.get(raw, strip_vi(raw))


def detect_local_ip():
    """Tự lấy IP LAN thực của Raspberry Pi 4 (ví dụ 192.168.1.50)."""
    env_url = os.environ.get("ROBI_PUBLIC_URL", "").strip()
    if env_url:
        return env_url, True
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            return ip, False
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip, False
    except Exception:
        pass
    return "127.0.0.1", False


# ==============================================================================
# PURE-PYTHON QR ENCODER (Version 1-4, ECC-L, Byte mode) - Fallback khi chưa cài qrcode
# ==============================================================================
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_encode(data, ec_len):
    gen = [1]
    for i in range(ec_len):
        nxt = [0] * (len(gen) + 1)
        for j, g in enumerate(gen):
            nxt[j] ^= g
            nxt[j + 1] ^= _gf_mul(g, _GF_EXP[i])
        gen = nxt
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data):]


# (version, total_data_codewords_L, ec_codewords_L, alignment_centers)
_QR_VERSIONS_L = [
    (1, 19, 7, []),
    (2, 34, 10, [6, 18]),
    (3, 55, 15, [6, 22]),
    (4, 80, 20, [6, 26]),
]


def _make_qr_matrix_pure(text):
    """Tạo ma trận QR chuẩn ISO/IEC 18004 (Version 1-4, ECC-L, Mask 0) không cần thư viện ngoài."""
    raw = text.encode("utf-8")
    chosen = None
    for ver, data_cw, ec_cw, aligns in _QR_VERSIONS_L:
        # 4 bits mode + 8 bits len + 8*len(raw) bits <= data_cw * 8
        if len(raw) + 2 <= data_cw:
            chosen = (ver, data_cw, ec_cw, aligns)
            break
    if chosen is None:
        raw = raw[:78]
        chosen = _QR_VERSIONS_L[-1]

    ver, data_cw, ec_cw, aligns = chosen
    size = 17 + 4 * ver

    # 1. Encode bitstream (Byte mode 0100)
    bits = [0, 1, 0, 0]
    n = len(raw)
    for b in range(7, -1, -1):
        bits.append((n >> b) & 1)
    for byte in raw:
        for b in range(7, -1, -1):
            bits.append((byte >> b) & 1)
    max_bits = data_cw * 8
    for _ in range(min(4, max_bits - len(bits))):
        bits.append(0)
    while len(bits) % 8 != 0:
        bits.append(0)
    codewords = []
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        codewords.append(v)
    pad_bytes = [0xEC, 0x11]
    pidx = 0
    while len(codewords) < data_cw:
        codewords.append(pad_bytes[pidx & 1])
        pidx += 1

    ec = _rs_encode(codewords, ec_cw)
    all_cw = codewords + ec
    all_bits = []
    for cw in all_cw:
        for b in range(7, -1, -1):
            all_bits.append((cw >> b) & 1)

    # 2. Function patterns
    mat = [[None] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_fn(r, c, val):
        if 0 <= r < size and 0 <= c < size:
            mat[r][c] = bool(val)
            is_func[r][c] = True

    def place_finder(r0, c0):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_fn(r, c, in_outer and (on_border or in_center))

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Alignment patterns
    for ar in aligns:
        for ac in aligns:
            if (ar == 6 and ac == 6) or (ar == 6 and ac == size - 7) or (ar == size - 7 and ac == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = max(abs(dr), abs(dc)) != 1
                    set_fn(ar + dr, ac + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        set_fn(6, i, i % 2 == 0)
        set_fn(i, 6, i % 2 == 0)

    # Reserve format info & dark module
    for i in range(9):
        if i != 6:
            set_fn(8, i, False)
            set_fn(i, 8, False)
    for i in range(8):
        set_fn(8, size - 1 - i, False)
        set_fn(size - 1 - i, 8, False)
    set_fn(size - 8, 8, True)

    # 3. Place data bits (Mask 0: (r + c) % 2 == 0)
    bi = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    bit = all_bits[bi] if bi < len(all_bits) else 0
                    bi += 1
                    if (r + c) % 2 == 0:
                        bit ^= 1
                    mat[r][c] = bool(bit)
        col -= 2
        upward = not upward

    # 4. Write Format Info for ECC-L (01) + Mask 0 (000) -> 15-bit format string: 111011111000100
    fmt = "111011111000100"
    fmt_bits = [ch == "1" for ch in fmt]
    coords_a = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
                (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    coords_b = [(size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
                (size - 5, 8), (size - 6, 8), (size - 7, 8),
                (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
                (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1)]
    for i in range(15):
        r1, c1 = coords_a[i]
        r2, c2 = coords_b[i]
        mat[r1][c1] = fmt_bits[i]
        mat[r2][c2] = fmt_bits[i]

    return mat


def generate_qr_matrix(url):
    """Ưu tiên thư viện qrcode nếu có, tự động dự phòng sang bộ mã hóa QR thuần Python."""
    try:
        import qrcode
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=1,
            border=0,
        )
        qr.add_data(url)
        qr.make(fit=True)
        return qr.get_matrix()
    except Exception:
        return _make_qr_matrix_pure(url)


class OledDisplayManager:
    """Quản lý hiển thị OLED 1.3" (128x64) nền: hiện QR khi rảnh, hiện công việc khi đang giao hàng/dẫn đường."""

    def __init__(self, port=8080, i2c_bus=1, i2c_addr=0x3C, state_provider=None):
        self.port = int(port)
        self.i2c_bus = int(i2c_bus)
        self.i2c_addr = int(i2c_addr)
        self.state_provider = state_provider

        self._device = None
        self._canvas_cls = None
        self._stop = threading.Event()
        self._thread = None
        self._cached_url = ""
        self._cached_qr = None
        self._last_ip_check = 0.0
        self._last_render_sig = None

    def start(self):
        """Khởi động OLED an toàn (không làm lỗi server khi chạy trên PC hoặc chưa gắn màn OLED)."""
        try:
            from luma.core.interface.serial import i2c
            from luma.core.render import canvas
            from luma.oled.device import sh1106, ssd1306

            serial = i2c(port=self.i2c_bus, address=self.i2c_addr)
            try:
                self._device = sh1106(serial, width=128, height=64)
            except Exception:
                self._device = ssd1306(serial, width=128, height=64)
            self._canvas_cls = canvas
            print(f"[OLED] Đã kết nối màn hình OLED 128x64 (I2C bus {self.i2c_bus}, 0x{self.i2c_addr:02X}).")
        except Exception as e:
            self._device = None
            print(f"[OLED] Không có màn hình OLED phần cứng ({e}) -> Bỏ qua hiển thị OLED.")
            return False

        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._device is not None:
            try:
                self._device.clear()
            except Exception:
                pass

    def _get_website_url(self):
        now = time.monotonic()
        if not self._cached_url or (now - self._last_ip_check) >= 15.0:
            self._last_ip_check = now
            ip_or_url, is_full = detect_local_ip()
            if is_full:
                url = ip_or_url
            else:
                url = f"http://{ip_or_url}:{self.port}" if self.port != 80 else f"http://{ip_or_url}"
            if url != self._cached_url:
                self._cached_url = url
                self._cached_qr = generate_qr_matrix(url)
                self._last_render_sig = None
        return self._cached_url, self._cached_qr

    def _loop(self):
        while not self._stop.is_set():
            try:
                info = self.state_provider() if callable(self.state_provider) else {}
                self._render(info or {})
            except Exception:
                pass
            self._stop.wait(0.45)

    def _render(self, info):
        if self._device is None or self._canvas_cls is None:
            return

        mission = info.get("active_mission")
        nav_state = str(info.get("nav_state") or "IDLE").upper()
        target_store = str(info.get("target_store") or "")
        bottle_avoid = nav_state.startswith("HW_AVOID_") or nav_state.startswith("AVOID_")

        if nav_state == "EMERGENCY_STOP":
            sig = ("ESTOP",)
            if sig == self._last_render_sig:
                return
            self._last_render_sig = sig
            with self._canvas_cls(self._device) as draw:
                draw.rectangle((0, 0, 127, 15), fill="white")
                draw.text((22, 3), "DUNG KHAN CAP", fill="black")
                draw.text((12, 26), "Robot da tam dung", fill="white")
                draw.text((16, 42), "Vui long kiem tra", fill="white")
            return

        # 1. ĐANG CÓ ĐƠN GIAO HÀNG -> ẨN QR, HIỆN CÔNG VIỆC ĐANG LÀM
        if mission:
            st = str(mission.get("status") or "").upper()
            src = station_ascii(mission.get("store"))[:14]
            dst = station_ascii(mission.get("destination"))[:14]
            item = strip_vi(mission.get("item") or "Buu pham")[:15]

            if bottle_avoid:
                header = "DANG NE CHAI NUOC"
                note = "Dang tranh vat can"
            elif st in ("GOING_TO_PICKUP", "PENDING"):
                header = "DANG DEN LAY HANG"
                note = f"Toi: {src}"
            elif st == "AT_PICKUP":
                header = "CHO DAT BUU PHAM"
                note = f"Tai: {src}"
            elif st in ("GOING_TO_DROPOFF", "EN_ROUTE"):
                header = "DANG GIAO HANG"
                note = f"Den: {dst}"
            else:
                header = "CHO NHAN HANG"
                note = f"Tai: {dst}"

            sig = ("MISSION", header, src, dst, item, note)
            if sig == self._last_render_sig:
                return
            self._last_render_sig = sig

            with self._canvas_cls(self._device) as draw:
                draw.rectangle((0, 0, 127, 14), fill="white")
                hx = max(2, (128 - len(header) * 6) // 2)
                draw.text((hx, 2), header, fill="black")
                draw.text((2, 18), f"Tuyen: {src[:7]}->{dst[:7]}", fill="white")
                draw.text((2, 31), f"Hang: {item}", fill="white")
                draw.text((2, 44), note[:20], fill="white")
                draw.text((2, 54), "Robot ban - vui long cho", fill="white")
            return

        # 2. ĐANG DẪN ĐƯỜNG / TUẦN TRA -> ẨN QR, HIỆN ĐANG DẪN ĐƯỜNG
        if nav_state not in ("IDLE", "ARRIVED"):
            dst = station_ascii(target_store)[:15] if target_store else "Diem den"
            header = "DANG NE CHAI NUOC" if bottle_avoid else "DANG DAN DUONG"
            sig = ("NAV", header, dst)
            if sig == self._last_render_sig:
                return
            self._last_render_sig = sig

            with self._canvas_cls(self._device) as draw:
                draw.rectangle((0, 0, 127, 14), fill="white")
                hx = max(2, (128 - len(header) * 6) // 2)
                draw.text((hx, 2), header, fill="black")
                draw.text((4, 22), f"Dich: {dst}", fill="white")
                draw.text((4, 37), "Dang di chuyen...", fill="white")
                draw.text((4, 51), "Robot ban - vui long cho", fill="white")
            return

        # 3. ĐANG RẢNH (IDLE / ARRIVED) -> HIỂN THỊ MÃ QR TRUY CẬP WEBSITE
        url, qr_mat = self._get_website_url()
        sig = ("QR", url)
        if sig == self._last_render_sig:
            return
        self._last_render_sig = sig

        short_host = url.replace("http://", "").replace("https://", "")
        ip_part = short_host.split(":")[0][:15]
        port_part = f":{short_host.split(':')[1]}" if ":" in short_host else ""

        with self._canvas_cls(self._device) as draw:
            if qr_mat:
                n = len(qr_mat)
                # Vẽ nền trắng + mã QR đen (độ tương phản cao nhất để điện thoại quét tức thì)
                scale = 2 if (n * 2 + 4) <= 62 else 1
                qr_px = n * scale
                pad = max(2, (62 - qr_px) // 2)
                box_size = qr_px + pad * 2
                ox = 1
                oy = max(0, (64 - box_size) // 2)
                draw.rectangle((ox, oy, ox + box_size - 1, oy + box_size - 1), fill="white")
                for r in range(n):
                    row = qr_mat[r]
                    y0 = oy + pad + r * scale
                    for c in range(n):
                        if row[c]:
                            x0 = ox + pad + c * scale
                            if scale == 1:
                                draw.point((x0, y0), fill="black")
                            else:
                                draw.rectangle((x0, y0, x0 + scale - 1, y0 + scale - 1), fill="black")

            tx = 66
            draw.text((tx, 3), "BE ROBI", fill="white")
            draw.line((tx, 15, 125, 15), fill="white")
            draw.text((tx, 19), "Quet ma QR", fill="white")
            draw.text((tx, 30), "mo Website", fill="white")
            draw.text((tx, 43), ip_part[:10], fill="white")
            if len(ip_part) > 10:
                draw.text((tx, 53), ip_part[10:] + port_part, fill="white")
            elif port_part:
                draw.text((tx, 53), port_part, fill="white")

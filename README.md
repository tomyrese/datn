<p align="center">
  <img src="stickers_iuh_fet/iuh_logo_full.png" alt="Logo Trường Đại học Công nghiệp TP.HCM (IUH)" width="360">
</p>

<h1 align="center">Robot Tự Hành Hỗ Trợ Giao Nhận &amp; Tương Tác Khách Hàng (Bé Robi)</h1>

<p align="center">
  <strong>Đề tài Khoá luận Tốt nghiệp</strong> — Khoa Công nghệ Điện tử, Trường Đại học Công nghiệp TP. Hồ Chí Minh (IUH)<br>
  <em>Thiết kế và triển khai Robot tự hành hỗ trợ giao nhận và tương tác khách hàng tại các Trung tâm thương mại trên nền tảng Raspberry Pi</em>
</p>

<p align="center">
  <strong>Chuyên ngành:</strong> Công nghệ Kỹ thuật Máy tính (<code>7480108</code>) &nbsp;|&nbsp;
  <strong>GVHD:</strong> ThS. Lê Lý Quyên Quyên &nbsp;|&nbsp;
  <strong>Lớp:</strong> DHDTMT18A (K18)<br>
  <strong>Nhóm thực hiện:</strong> Nguyễn Phú Quý (<code>22659651</code>) &nbsp;·&nbsp; Lê Minh Ngọc (<code>22652411</code>) &nbsp;|&nbsp;
  <strong>Thời gian:</strong> 12/2026
</p>

---

## 1. Tổng quan hệ thống

Hệ thống robot tự hành 4 bánh (**Bé Robi**) được xây dựng trên nền tảng **Raspberry Pi 4 Model B (4GB)** chạy hệ điều hành Linux (Raspberry Pi OS 64-bit), kết hợp bo mạch mở rộng **Carrier Board 2 lớp** thiết kế trên KiCad (`58.50 × 36.85 mm`), phục vụ hai nhóm nhiệm vụ chính trong mô hình trung tâm thương mại 4 trạm:

- **Điều hướng tự hành & né vật cản:** Bám vạch bằng cảm biến hồng ngoại 3 kênh `TCRT5000`, tìm đường ngắn nhất bằng `BFS` trên đồ thị 4 trạm (*Quầy Lễ tân, Shop quần áo, Katinat, KFC*), đo khoảng cách hai bên bằng 2 cảm biến siêu âm `HC-SR04` (chạy trực tiếp mức logic `3.3V`, không cần cầu phân áp) và thực hiện chu trình né vật cản / né chai nước **7 pha hình thang**.
- **Thị giác máy tính AI tiết kiệm pin:** Chạy mô hình lượng tử hoá **TFLite `EfficientDet-Lite0 INT8`** trực tiếp trên CPU Raspberry Pi 4 để phát hiện chai nước (kể cả chai nhựa trong suốt nhờ quét phóng to vùng giữa + `CLAHE`) và **chai xịt D-CHEM 450ml**; tự động tắt Camera (`0% CPU`) khi robot ở trạng thái chờ.
- **Tương tác & Web Dashboard đa nền tảng:** Màn hình `OLED 1.3"` I²C hiển thị mã QR động để khách/nhân viên quét mở giao diện Web (`HTTP :8080` & `HTTPS :8443` hỗ trợ Micro trên PC/điện thoại), **loa Bluetooth JBL Go 4 (màu hồng, `4.2 W RMS`)** kết nối không dây trực tiếp với Raspberry Pi 4 để phát thông báo/giọng nói (`TTS`, mặc định luôn bật — `Google Translate TTS` + cache MP3 `0ms`, `1.22×`, dự phòng `espeak-ng` offline), tự động phát loa khi khởi động, dẫn đường và giao hàng; phân quyền 3 vai trò (`guest`, `manager`, `admin`) và **Chatbox Bé Robi** kèm 4 lớp bảo mật AI.

<p align="center">
  <img src="images/system_architecture.png" alt="Sơ đồ tổng thể kiến trúc hệ thống" width="760"><br>
  <em>Hình 1: Sơ đồ tổng thể kiến trúc hệ thống robot tự hành trên nền tảng Raspberry Pi 4</em>
</p>

---

## 2. Cấu trúc thư mục

```text
.
├── code/
│   ├── python/
│   │   ├── config.py                 # Bảng ánh xạ chân GPIO đồng bộ với PCB Carrier Board
│   │   ├── motor_controller.py       # Điều khiển 4 động cơ TT qua 2x TB6612FNG (PWM 1 kHz)
│   │   ├── ultrasonic_sensor.py      # Đọc 2 cảm biến siêu âm HC-SR04 3.3V (lọc trung vị 3 mẫu)
│   │   ├── oled_display.py           # Hiển thị mã QR động & trạng thái lên OLED 1.3" I²C
│   │   ├── bottle_detector.py        # Nhận diện chai nước & chai xịt D-CHEM (TFLite EfficientDet-Lite0 INT8)
│   │   ├── autonomous_navigator.py   # Bộ điều hướng tự hành 20 Hz, BFS 4 trạm & chu trình né 7 pha
│   │   ├── auto_drive.py             # Thuật toán bám vạch & tránh vật cản cơ bản
│   │   ├── test_left_motors.py       # Kiểm thử cụm động cơ Trái
│   │   ├── test_right_motors.py      # Kiểm thử cụm động cơ Phải
│   │   ├── test_all_motors.py        # Kiểm thử đồng bộ 4 động cơ
│   │   ├── test_ultrasonic.py        # Kiểm thử 2 cảm biến siêu âm
│   │   ├── diagnose_right_pins.py    # Chẩn đoán chân điều khiển bên Phải
│   │   ├── requirements.txt          # Danh sách thư viện Python
│   │   └── models/
│   │       └── efficientdet_lite0_rpi.tflite
│   └── website/
│       ├── server.py                 # Máy chủ HTTP/REST đa luồng (cổng 8080) & API Chatbox
│       ├── index.html                # Giao diện SPA (Bản đồ, Hỏi đáp, Giao hàng, Điều hành, Hệ thống)
│       ├── app.js                    # Logic giao diện & Web Speech API (vi-VN)
│       ├── style.css                 # Giao diện responsive Desktop / Mobile
│       └── data/                     # Dữ liệu JSON cục bộ (users, missions, notifications, logs)
├── images/                           # Hình ảnh kiến trúc, PCB, mô hình thực tế, Web & biểu đồ
├── robot_electronics.kicad_pro       # Dự án KiCad Carrier Board 2 lớp
├── robot_electronics.kicad_sch       # Sơ đồ nguyên lý mạch mở rộng
├── robot_electronics.kicad_pcb       # Bản vẽ PCB 2 lớp (58.50 × 36.85 mm)
├── stickers_iuh_fet/                 # Logo IUH & bộ nhãn dán IUH - FET cho thân robot
└── .gitignore
```

---

## 3. Phần cứng & Thiết kế PCB Carrier Board

- **Bộ xử lý trung tâm:** Raspberry Pi 4 Model B (4GB RAM)
- **Nguồn:** Pin Li-ion 3S2P `11.1V` (`5200 mAh`, `57.72 Wh`) + công tắc `10A` + cầu chì `7.5A` + mạch hạ áp Buck `XL4015` (`5.1V / 5A`)
- **Truyền động:** 4 động cơ giảm tốc vàng TT (`3–6VDC`, `1:48`) + 2 mạch driver `TB6612FNG`
- **Cảm biến & Ngoại vi:** 2× `HC-SR04` (`3.3V`), `TCRT5000` 3 kênh, `Pi Camera V1.3` (`OV5647` CSI), `OLED 1.3"` I²C (`SH1106`/`SSD1306`), **loa Bluetooth JBL Go 4 (màu hồng, Bluetooth `5.3`, `4.2 W RMS`, `IP67`, pin `7 giờ`)**

<p align="center">
  <img src="images/pcb_schematic.png" alt="Sơ đồ nguyên lý Carrier Board KiCad" width="760"><br>
  <em>Hình 2: Sơ đồ nguyên lý bo mạch mở rộng Carrier Board 2 lớp trên KiCad 10 (Rev 16.0)</em>
</p>

<p align="center">
  <img src="images/pcb_2d.png" alt="Bản vẽ bố trí mạch in 2 lớp" width="46%">
  &nbsp;
  <img src="images/pcb_3d.png" alt="Mô hình 3D bo mạch Carrier Board" width="46%"><br>
  <em>Hình 3: Bản vẽ bố trí PCB 2 lớp (58.50 × 36.85 mm) và mô hình 3D đẳng giác</em>
</p>

### Mô hình thực tế

<p align="center">
  <img src="images/pcb_real.jpg" alt="Bo mạch thực tế sau gia công" width="46%">
  &nbsp;
  <img src="images/robot_inside.jpg" alt="Bố trí phần cứng bên trong robot" width="46%"><br>
  <em>Hình 4: Bo mạch Carrier Board thực tế sau gia công (trái) và bố trí phần cứng bên trong robot (phải)</em>
</p>

<p align="center">
  <img src="images/robot_final.jpg" alt="Mô hình robot tự hành hoàn thiện" width="760"><br>
  <em>Hình 5: Mô hình robot tự hành hoàn thiện thực tế (mặt trước và hai bên hông)</em>
</p>

### Bảng phân bố chân GPIO

| Khối chức năng | Header Pin (Pi 4) | BCM GPIO | Ghi chú |
|---|---|---|---|
| Nguồn logic & Mass | Pin `1` (`+3V3`), Pin `6, 39` (`GND`) | — | Cấp `3.3V` cho HC-SR04, TCRT5000, OLED, STBY TB6612 |
| Nguồn 5V (Buck XL4015) | Pin `2, 4` (`+5V_PWR`) | — | Ngõ ra Buck `5.1V` |
| Driver Trái (`U_TB1`) | Pin `33` (`PWM`), `37` (`IN1`), `35` (`IN2`) | `GPIO 13, 26, 19` | Hardware `PWM1`, `1 kHz`, STBY nối cứng `3.3V` |
| Driver Phải (`U_TB2`) | Pin `32` (`PWM`), `36` (`IN1`), `38` (`IN2`) | `GPIO 12, 16, 20` | Hardware `PWM0`, `1 kHz`, STBY nối cứng `3.3V` |
| Siêu âm Trái (`U_US1`) | Pin `11` (`TRIG`), `13` (`ECHO`) | `GPIO 17, 27` | Nguồn `3.3V`, Echo nối trực tiếp GPIO |
| Siêu âm Phải (`U_US2`) | Pin `16` (`TRIG`), `18` (`ECHO`) | `GPIO 23, 24` | Nguồn `3.3V`, Echo nối trực tiếp GPIO |
| Dò line 3 kênh (`U_LINE`) | Pin `19` (`L`), `21` (`C`), `23` (`R`) | `GPIO 10, 9, 11` | TCRT5000 (`3.3V`) |
| Màn hình OLED (`J_OLED`) | Pin `3` (`SDA`), `5` (`SCL`) | `GPIO 2, 3` | I²C1, địa chỉ `0x3C` |

---

## 4. Nhận diện vật cản AI & Chu trình né 7 pha

Sử dụng mô hình `efficientdet_lite0_rpi.tflite` (COCO 90 lớp, lượng tử hoá `INT8`, đầu vào `320×320`, tối đa `10 FPS` trên 2 luồng CPU):

- **Nhóm chai nước:** `bottle` (`43`), `wine glass` (`45`), `cup` (`46`), `vase` (`85`) — kết hợp lượt quét thứ 2 phóng to vùng giữa + `CLAHE` để bắt tốt chai nhựa trong suốt.
- **Chai xịt D-CHEM 450ml:** Tách nhóm riêng `SPRAY_CAN_IDS = {76}` (nhãn `cell phone` mà `EfficientDet-Lite0` gán cho chai D-CHEM), áp dụng ngưỡng cao hơn (`SPRAY_CAN_CONF_THRESH = 0.36`), lọc tỷ lệ đứng (`h/w >= 1.60`) và chỉ xét trong hành lang giữa khung hình để hạn chế báo nhầm.
- **Kích hoạt né:** Khi kích thước vật thể đạt `>= 92%` khung chuẩn ở giữa màn hình (`TARGET_TRIGGER_RATIO = 0.92`) → phát tín hiệu kích hoạt chu trình né **7 pha hình thang**.

<p align="center">
  <img src="images/avoid_7phase.png" alt="Quỹ đạo chu trình né chai nước 7 pha hình thang" width="700"><br>
  <em>Hình 6: Quỹ đạo chu trình né vật cản 7 pha hình thang</em>
</p>

<p align="center">
  <img src="images/ai_detect_far.png" alt="Nhận diện chai nước khi còn xa" width="38%">
  &nbsp;
  <img src="images/ai_detect_near.png" alt="Nhận diện chai nước đạt ngưỡng né" width="38%"><br>
  <em>Hình 7: Thực nghiệm nhận diện chai nước bằng EfficientDet-Lite0 INT8 — khi còn xa (trái) và đạt ngưỡng né khung đỏ (phải)</em>
</p>

---

## 5. Giao diện Web Dashboard

| Bản đồ 2D & Điều hướng | Trợ lý Hỏi đáp Bé Robi |
| :---: | :---: |
| ![Giao diện Bản đồ 2D](images/web_map.png) | ![Giao diện Hỏi đáp Bé Robi](images/web_chat.png) |
| **Quản lý Giao hàng** | **Điều hành & Giám sát Camera** |
| ![Giao diện Quản lý Giao hàng](images/web_delivery.png) | ![Giao diện Điều hành & Giám sát](images/web_control.png) |

---

## 6. Cài đặt & Chạy hệ thống

### 1. Cài thư viện Python (trên Raspberry Pi OS 64-bit)

```bash
cd code/python
pip3 install -r requirements.txt
```

### 2. Cấu hình Trợ lý hỏi đáp AI (tuỳ chọn)

Các tệp chứa API Key (`code/website/api_config.json`, `code/website/data/ai_config.json`, `code/website/data/sessions.json`) đã được đưa vào `.gitignore` để bảo mật. Khi triển khai mới, bạn có thể tạo `code/website/api_config.json` theo mẫu (hoặc cấu hình trực tiếp trong tab **Hệ thống** trên Web Dashboard):

```json
{
  "provider": "openrouter",
  "apiKey": "<YOUR_OPENROUTER_API_KEY>",
  "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
  "temperature": 0.6,
  "maxTokens": 800
}
```

### 3. Khởi động máy chủ Web & hệ thống điều khiển

```bash
cd code/website
python3 server.py
```

Truy cập giao diện tại `http://<IP_RASPBERRY_PI>:8080` (hoặc quét mã QR hiển thị trên màn hình OLED `1.3"`). Để dùng nút **Micro** trên PC hoặc điện thoại, truy cập `https://<IP_RASPBERRY_PI>:8443/chat` (hoặc bấm nút Micro trên `:8080` để web tự chuyển sang HTTPS `:8443`).

### 4. Các script kiểm thử phần cứng

```bash
cd code/python
python3 test_left_motors.py
python3 test_right_motors.py
python3 test_all_motors.py
python3 test_ultrasonic.py
```

---

## 7. Kết quả thực nghiệm nổi bật

| Hạng mục | Kết quả đạt được |
|---|---|
| Truyền động 4 bánh & PWM | Hoạt động ổn định ở `PWM 1 kHz`, nguồn Buck `5.1V` không sụt áp |
| Điều hướng & Bám vạch | `20 Hz`, khớp ngã rẽ `(1-1-1)` đạt **10/10** lượt thử |
| Siêu âm `HC-SR04` (`3.3V`) | Sai số **≤ 1.4 cm** (dưới `100 cm`), dừng khẩn cấp **< 80 ms** |
| Tối ưu năng lượng & Pin | CPU khi chờ giảm còn **~6%** (tắt Camera), thời gian chạy pin đạt **2.6 – 3.2 giờ** |
| Web Dashboard & OLED QR | Độ trễ **< 150 ms** (Wi-Fi LAN), quét QR **1–2 giây**, phân quyền 3 vai trò & 4 lớp bảo mật AI |

<p align="center">
  <img src="images/cpu_benchmark.png" alt="Biểu đồ so sánh CPU Raspberry Pi 4" width="46%">
  &nbsp;
  <img src="images/battery_benchmark.png" alt="Biểu đồ so sánh thời lượng pin Li-ion 3S2P" width="46%"><br>
  <em>Hình 8: So sánh mức sử dụng CPU (trái) và thời lượng vận hành pin Li-ion 3S2P (phải) trước & sau khi tối ưu</em>
</p>

---

## 8. Bộ nhãn dán IUH – Khoa Công nghệ Điện tử

<p align="center">
  <img src="stickers_iuh_fet/iuh_sticker_sheet.png" alt="Bộ sticker IUH - Khoa Công nghệ Điện tử" width="520"><br>
  <em>Bộ sticker trang trí robot (khổ A4) lưu tại <code>stickers_iuh_fet/</code></em>
</p>

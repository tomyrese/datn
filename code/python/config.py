"""
Cấu hình chân GPIO Raspberry Pi 4 cho Bo mạch Robot Carrier 2 Lớp Siêu Nhỏ Gọn (2-Layer PCB 58.5 x 36.85 mm)
Đã đồng bộ 100% với Sơ đồ nguyên lý robot_electronics.kicad_sch và Bo mạch PCB robot_electronics.kicad_pcb:
  - 100% linh kiện chuẩn pitch 2.54mm
  - Kiến trúc Star-Tree GND (0 Mass Loop)
  - Độ rộng đường mạch 0.52mm - 1.15mm, khoảng cách cách điện >= 0.22mm (0 DRC Error)
"""

# ==============================================================================
# 1. BẢNG ÁNH XẠ CHÂN ĐIỀU KHIỂN DRIVER TB6612 BÊN TRÁI (U_TB1)
# Điều khiển đồng thời 2 bánh bên trái:
#   - Động cơ Trước - Trái (J_M1: /M1_A, /M1_B)
#   - Động cơ Sau   - Trái (J_M2: /M2_A, /M2_B)
# Lưu ý: Chân STBY (Pad 4) và VCC logic (Pad 10) của U_TB1 được nối cứng vào
# đường nguồn /+3V3_LOGIC (Header Pin 1) trên PCB để luôn sẵn sàng hoạt động.
# ==============================================================================
LEFT_MOTORS_CONFIG = {
    # Chân băm xung PWM điều khiển tốc độ (/PWMA_L: U_TB1 Pad 1 & Pad 7)
    # Header Pi 4 Pin 33 -> BCM GPIO 13 (Hardware PWM1)
    "PWM_PIN": 13,

    # Chân định hướng 1 (/AIN1_L: U_TB1 Pad 3 & Pad 5)
    # Header Pi 4 Pin 37 -> BCM GPIO 26
    "IN1_PIN": 26,

    # Chân định hướng 2 (/AIN2_L: U_TB1 Pad 2 & Pad 6)
    # Header Pi 4 Pin 35 -> BCM GPIO 19
    "IN2_PIN": 19,

    # Chân STBY nối cứng lên /+3V3_LOGIC (Header Pin 1) trên PCB 2 lớp
    "STBY_PIN": None,
}

# ==============================================================================
# 2. BẢNG ÁNH XẠ CHÂN ĐIỀU KHIỂN DRIVER TB6612 BÊN PHẢI (U_TB2)
# Điều khiển đồng thời 2 bánh bên phải:
#   - Động cơ Trước - Phải (J_M3: /M3_A, /M3_B)
#   - Động cơ Sau   - Phải (J_M4: /M4_A, /M4_B)
# Lưu ý: Chân STBY (Pad 4) và VCC logic (Pad 10) của U_TB2 được nối cứng vào
# đường nguồn /+3V3_LOGIC (Header Pin 1) trên PCB.
# ==============================================================================
RIGHT_MOTORS_CONFIG = {
    # Chân băm xung PWM điều khiển tốc độ (/PWMA_R: U_TB2 Pad 1 & Pad 7)
    # Header Pi 4 Pin 32 -> BCM GPIO 12 (Hardware PWM0)
    "PWM_PIN": 12,

    # Đã đảo IN1/IN2 đồng bộ với test/lio.py để 2 bánh phải quay tiến cùng chiều 2 bánh trái
    # Header Pi 4 Pin 38 -> BCM GPIO 20
    "IN1_PIN": 20,

    # Header Pi 4 Pin 36 -> BCM GPIO 16
    "IN2_PIN": 16,

    # Chân STBY nối cứng lên /+3V3_LOGIC (Header Pin 1) trên PCB 2 lớp
    "STBY_PIN": None,
}

# ==============================================================================
# 3. BẢNG ÁNH XẠ CHÂN 2 CẢM BIẾN SIÊU ÂM HC-SR04 (U_US1 TRÁI & U_US2 PHẢI)
# Nguồn nuôi VCC = /+3V3_LOGIC (Header Pin 1, 3.3V).
# Do sử dụng nguồn 3.3V, chân Echo xuất mức logic 3.3V nối thẳng vào GPIO
# Raspberry Pi 4 (không cần mạch cầu phân áp).
# ==============================================================================
ULTRASONIC_CONFIG = {
    # Cảm biến siêu âm Trái (U_US1)
    "LEFT": {
        "TRIG_PIN": 17,  # Header Pin 11 (BCM GPIO 17) -> /TRIG_L
        "ECHO_PIN": 27,  # Header Pin 13 (BCM GPIO 27) -> /ECHO_L (trực tiếp 3.3V)
    },
    # Cảm biến siêu âm Phải (U_US2)
    "RIGHT": {
        "TRIG_PIN": 23,  # Header Pin 16 (BCM GPIO 23) -> /TRIG_R
        "ECHO_PIN": 24,  # Header Pin 18 (BCM GPIO 24) -> /ECHO_R (trực tiếp 3.3V)
    }
}

# ==============================================================================
# 4. BẢNG ÁNH XẠ CẢM BIẾN DÒ LINE 3 KÊNH (U_LINE - TCRT5000 3CH)
# Nguồn nuôi VCC = /+3V3_LOGIC (Header Pin 1), xuất tín hiệu số 3.3V trực tiếp
# ==============================================================================
LINE_SENSOR_CONFIG = {
    "LEFT_PIN": 10,    # Header Pin 19 (BCM GPIO 10) -> /LINE_L (U_LINE Pad 4)
    "CENTER_PIN": 9,   # Header Pin 21 (BCM GPIO 9)  -> /LINE_C (U_LINE Pad 3)
    "RIGHT_PIN": 11,   # Header Pin 23 (BCM GPIO 11) -> /LINE_R (U_LINE Pad 2)
}

# ==============================================================================
# 5. BẢNG ÁNH XẠ MÀN HÌNH OLED 1.3 INCH I2C (J_OLED - SH1106 / SSD1306)
# Nguồn nuôi VCC = /+3V3_LOGIC (Header Pin 1), giao tiếp chuẩn I2C1 phần cứng
# ==============================================================================
OLED_I2C_CONFIG = {
    "I2C_BUS": 1,
    "I2C_ADDRESS": 0x3C,
    "SDA_PIN": 2,      # Header Pin 3 (BCM GPIO 2) -> /I2C_SDA (J_OLED Pad 4)
    "SCL_PIN": 3,      # Header Pin 5 (BCM GPIO 3) -> /I2C_SCL (J_OLED Pad 3)
    "SDA_PHYSICAL_PIN": 3,
    "SCL_PHYSICAL_PIN": 5,
}

# ==============================================================================
# 6. BẢNG THAM CHIẾU CHÂN VẬT LÝ (PHYSICAL PIN HEADER 2x20 TRÊN U_PI4)
# ==============================================================================
LEFT_MOTORS_PHYSICAL_PINS = {
    "PWMA_L": 33,  # Header Pin 33 (BCM GPIO 13)
    "AIN2_L": 35,  # Header Pin 35 (BCM GPIO 19)
    "AIN1_L": 37,  # Header Pin 37 (BCM GPIO 26)
    "STBY_L": 1,   # Nối cứng /+3V3_LOGIC (Header Pin 1)
}

RIGHT_MOTORS_PHYSICAL_PINS = {
    "PWMA_R": 32,  # Header Pin 32 (BCM GPIO 12)
    "AIN1_R": 36,  # Header Pin 36 (BCM GPIO 16)
    "AIN2_R": 38,  # Header Pin 38 (BCM GPIO 20)
    "STBY_R": 1,   # Nối cứng /+3V3_LOGIC (Header Pin 1)
}

ULTRASONIC_PHYSICAL_PINS = {
    "TRIG_L": 11,  # Header Pin 11 (BCM GPIO 17)
    "ECHO_L": 13,  # Header Pin 13 (BCM GPIO 27)
    "TRIG_R": 16,  # Header Pin 16 (BCM GPIO 23)
    "ECHO_R": 18,  # Header Pin 18 (BCM GPIO 24)
}

LINE_SENSOR_PHYSICAL_PINS = {
    "LINE_L": 19,  # Header Pin 19 (BCM GPIO 10)
    "LINE_C": 21,  # Header Pin 21 (BCM GPIO 9)
    "LINE_R": 23,  # Header Pin 23 (BCM GPIO 11)
}

# Danh mục tổng hợp toàn bộ 19 chân kết nối trên Socket 40-pin U_PI4
SCHEMATIC_PINOUT_TABLE = [
    {"pin": 1,  "net": "/+3V3_LOGIC", "bcm": "-",       "voltage": "3.3V", "device": "U_TB1, U_TB2 (VCC/STBY), U_US1, U_US2 (HC-SR04), U_LINE, J_OLED"},
    {"pin": 2,  "net": "/+5V_PWR",    "bcm": "-",       "voltage": "5.1V", "device": "Ngõ ra Buck XL4015 (U1) cấp nguồn Raspberry Pi 4"},
    {"pin": 3,  "net": "/I2C_SDA",    "bcm": "GPIO 2",  "voltage": "3.3V", "device": "J_OLED Pad 4 (Dữ liệu I2C SDA màn hình OLED 1.3\")"},
    {"pin": 4,  "net": "/+5V_PWR",    "bcm": "-",       "voltage": "5.1V", "device": "Ngõ ra Buck XL4015 (U1) song song Pin 2"},
    {"pin": 5,  "net": "/I2C_SCL",    "bcm": "GPIO 3",  "voltage": "3.3V", "device": "J_OLED Pad 3 (Xung nhịp I2C SCL màn hình OLED 1.3\")"},
    {"pin": 6,  "net": "GND",         "bcm": "-",       "voltage": "0V",   "device": "Nhánh Mass công suất Star-Tree GND"},
    {"pin": 11, "net": "/TRIG_L",     "bcm": "GPIO 17", "voltage": "3.3V", "device": "U_US1 Pad 2 (Xung kích siêu âm Trái HC-SR04)"},
    {"pin": 13, "net": "/ECHO_L",     "bcm": "GPIO 27", "voltage": "3.3V", "device": "U_US1 Pad 3 (Xung phản hồi Echo siêu âm Trái 3.3V trực tiếp)"},
    {"pin": 16, "net": "/TRIG_R",     "bcm": "GPIO 23", "voltage": "3.3V", "device": "U_US2 Pad 2 (Xung kích siêu âm Phải HC-SR04)"},
    {"pin": 18, "net": "/ECHO_R",     "bcm": "GPIO 24", "voltage": "3.3V", "device": "U_US2 Pad 3 (Xung phản hồi Echo siêu âm Phải 3.3V trực tiếp)"},
    {"pin": 19, "net": "/LINE_L",     "bcm": "GPIO 10", "voltage": "3.3V", "device": "U_LINE Pad 4 (Cảm biến dò line TCRT5000 kênh Trái)"},
    {"pin": 21, "net": "/LINE_C",     "bcm": "GPIO 9",  "voltage": "3.3V", "device": "U_LINE Pad 3 (Cảm biến dò line TCRT5000 kênh Giữa)"},
    {"pin": 23, "net": "/LINE_R",     "bcm": "GPIO 11", "voltage": "3.3V", "device": "U_LINE Pad 2 (Cảm biến dò line TCRT5000 kênh Phải)"},
    {"pin": 32, "net": "/PWMA_R",     "bcm": "GPIO 12", "voltage": "3.3V", "device": "U_TB2 Pad 1 & 7 (Xung PWM0 điều tốc 2 động cơ Phải)"},
    {"pin": 33, "net": "/PWMA_L",     "bcm": "GPIO 13", "voltage": "3.3V", "device": "U_TB1 Pad 1 & 7 (Xung PWM1 điều tốc 2 động cơ Trái)"},
    {"pin": 35, "net": "/AIN2_L",     "bcm": "GPIO 19", "voltage": "3.3V", "device": "U_TB1 Pad 2 & 6 (Logic đảo chiều 2 cụm động cơ Trái)"},
    {"pin": 36, "net": "/AIN1_R",     "bcm": "GPIO 16", "voltage": "3.3V", "device": "U_TB2 Pad 3 & 5 (Logic đảo chiều 1 cụm động cơ Phải)"},
    {"pin": 37, "net": "/AIN1_L",     "bcm": "GPIO 26", "voltage": "3.3V", "device": "U_TB1 Pad 3 & 5 (Logic đảo chiều 1 cụm động cơ Trái)"},
    {"pin": 38, "net": "/AIN2_R",     "bcm": "GPIO 20", "voltage": "3.3V", "device": "U_TB2 Pad 2 & 6 (Logic đảo chiều 2 cụm động cơ Phải)"},
    {"pin": 39, "net": "GND",         "bcm": "-",       "voltage": "0V",   "device": "Nhánh Mass tín hiệu & driver Star-Tree GND"},
]

# ==============================================================================
# 7. THÔNG SỐ VẬN HÀNH PWM
# ==============================================================================
PWM_FREQUENCY_HZ = 1000  # Tần số băm xung chuẩn 1 kHz cho TB6612FNG
DEFAULT_SPEED = 60       # Tốc độ mặc định (60% Duty Cycle)

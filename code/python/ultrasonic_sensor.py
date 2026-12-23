"""
Mô-đun điều khiển hệ thống Cảm biến & Hiển thị trên Bo mạch Robot Carrier 2 Lớp:
  1. 2 Cảm biến Siêu âm HC-SR04 (U_US1 Trái & U_US2 Phải, nguồn VCC = 3.3V):
     * Cảm biến Trái (U_US1): TRIG_L = BCM 17 (Pin 11), ECHO_L = BCM 27 (Pin 13, trực tiếp 3.3V)
     * Cảm biến Phải (U_US2): TRIG_R = BCM 23 (Pin 16), ECHO_R = BCM 24 (Pin 18, trực tiếp 3.3V)
  2. Cảm biến Dò line 3 kênh TCRT5000 (U_LINE):
     * LINE_L = BCM 10 (Pin 19), LINE_C = BCM 9 (Pin 21), LINE_R = BCM 11 (Pin 23)
  3. Màn hình OLED 1.3 inch I2C (J_OLED):
     * I2C_SDA = BCM 2 (Pin 3), I2C_SCL = BCM 3 (Pin 5), Địa chỉ I2C = 0x3C
"""

import time
import sys
from config import ULTRASONIC_CONFIG, LINE_SENSOR_CONFIG, OLED_I2C_CONFIG

SOUND_SPEED_HALF = 17150.0
MIN_VALID_DISTANCE_CM = 2.0
MAX_VALID_DISTANCE_CM = 400.0
TIMEOUT_SECONDS = 0.035

try:
    import RPi.GPIO as GPIO
    HARDWARE_AVAILABLE = True
except (ImportError, RuntimeError):
    HARDWARE_AVAILABLE = False


class DualUltrasonicSensor:
    """Quản trị và thu thập dữ liệu từ 2 cảm biến siêu âm HC-SR04 Trái (U_US1) và Phải (U_US2)"""

    def __init__(self, use_hardware=True):
        self.is_hardware = HARDWARE_AVAILABLE and use_hardware
        self.left_trig = ULTRASONIC_CONFIG["LEFT"]["TRIG_PIN"]
        self.left_echo = ULTRASONIC_CONFIG["LEFT"]["ECHO_PIN"]
        self.right_trig = ULTRASONIC_CONFIG["RIGHT"]["TRIG_PIN"]
        self.right_echo = ULTRASONIC_CONFIG["RIGHT"]["ECHO_PIN"]

        if self.is_hardware:
            GPIO.setmode(GPIO.BCM)
            GPIO.setwarnings(False)
            GPIO.setup(self.left_trig, GPIO.OUT, initial=GPIO.LOW)
            GPIO.setup(self.left_echo, GPIO.IN)
            GPIO.setup(self.right_trig, GPIO.OUT, initial=GPIO.LOW)
            GPIO.setup(self.right_echo, GPIO.IN)
            time.sleep(0.05)
        else:
            self._sim_left = 48.0
            self._sim_right = 54.0

    def _read_single_sensor(self, trig_pin, echo_pin):
        if not self.is_hardware:
            return self._simulate_reading(trig_pin)

        GPIO.output(trig_pin, GPIO.LOW)
        time.sleep(0.000002)
        GPIO.output(trig_pin, GPIO.HIGH)
        time.sleep(0.000010)
        GPIO.output(trig_pin, GPIO.LOW)

        t_start = time.perf_counter()
        t_limit = t_start + TIMEOUT_SECONDS
        pulse_start = t_start

        while GPIO.input(echo_pin) == GPIO.LOW:
            pulse_start = time.perf_counter()
            if pulse_start > t_limit:
                return None

        pulse_end = pulse_start
        t_limit = pulse_start + TIMEOUT_SECONDS

        while GPIO.input(echo_pin) == GPIO.HIGH:
            pulse_end = time.perf_counter()
            if pulse_end > t_limit:
                return None

        pulse_duration = pulse_end - pulse_start
        distance_cm = pulse_duration * SOUND_SPEED_HALF

        if MIN_VALID_DISTANCE_CM <= distance_cm <= MAX_VALID_DISTANCE_CM:
            return round(distance_cm, 1)
        return None

    def read_left_cm(self):
        return self._read_single_sensor(self.left_trig, self.left_echo)

    def read_right_cm(self):
        return self._read_single_sensor(self.right_trig, self.right_echo)

    def read_both_cm(self, inter_sensor_delay=0.03):
        dist_left = self.read_left_cm()
        time.sleep(inter_sensor_delay)
        dist_right = self.read_right_cm()
        return dist_left, dist_right

    def read_filtered_both_cm(self, samples=3, sample_delay=0.02):
        left_samples = []
        right_samples = []
        for _ in range(samples):
            l, r = self.read_both_cm(inter_sensor_delay=sample_delay)
            if l is not None:
                left_samples.append(l)
            if r is not None:
                right_samples.append(r)
            time.sleep(sample_delay)

        med_l = sorted(left_samples)[len(left_samples) // 2] if left_samples else None
        med_r = sorted(right_samples)[len(right_samples) // 2] if right_samples else None
        return med_l, med_r

    def _simulate_reading(self, trig_pin):
        import random
        if trig_pin == self.left_trig:
            self._sim_left += random.uniform(-1.5, 1.5)
            self._sim_left = max(18.0, min(120.0, self._sim_left))
            return round(self._sim_left, 1)
        else:
            self._sim_right += random.uniform(-1.5, 1.5)
            self._sim_right = max(18.0, min(120.0, self._sim_right))
            return round(self._sim_right, 1)

    def cleanup(self):
        if self.is_hardware:
            try:
                GPIO.cleanup([self.left_trig, self.left_echo, self.right_trig, self.right_echo])
            except Exception:
                pass


class LineTrackingSensor:
    """Đọc trạng thái cảm biến dò line 3 kênh TCRT5000 (U_LINE: LINE_L=10, LINE_C=9, LINE_R=11)"""

    def __init__(self, use_hardware=True, black_is_low=True, samples=5):
        self.is_hardware = HARDWARE_AVAILABLE and use_hardware
        self.black_is_low = black_is_low  # True: phần cứng xuất 0 = VẠCH ĐEN, 1 = NỀN TRẮNG (giống lio.py)
        self.samples = max(1, int(samples))
        self.left_pin = LINE_SENSOR_CONFIG["LEFT_PIN"]
        self.center_pin = LINE_SENSOR_CONFIG["CENTER_PIN"]
        self.right_pin = LINE_SENSOR_CONFIG["RIGHT_PIN"]

        if self.is_hardware:
            GPIO.setmode(GPIO.BCM)
            GPIO.setwarnings(False)
            GPIO.setup(self.left_pin, GPIO.IN)
            GPIO.setup(self.center_pin, GPIO.IN)
            GPIO.setup(self.right_pin, GPIO.IN)

    def read_channels(self):
        """
        Đọc 3 kênh với lọc đa số (Majority Vote) và chuẩn hóa về:
          1 = Gặp VẠCH ĐEN (Line)
          0 = Nền trắng
        Khi phần cứng black_is_low=True:
          - Raw 0 0 0 (full đen)  -> chuẩn hóa 1 1 1 (ngã rẽ)
          - Raw 1 0 1 (center=0)  -> chuẩn hóa 0 1 0 (đi thẳng đúng line)
        """
        if not self.is_hardware:
            return {"left": 0, "center": 1, "right": 0}

        sum_l = sum_c = sum_r = 0
        threshold = (self.samples // 2) + 1
        for _ in range(self.samples):
            sum_l += int(GPIO.input(self.left_pin))
            sum_c += int(GPIO.input(self.center_pin))
            sum_r += int(GPIO.input(self.right_pin))
            time.sleep(0.0002)

        raw_l = 1 if sum_l >= threshold else 0
        raw_c = 1 if sum_c >= threshold else 0
        raw_r = 1 if sum_r >= threshold else 0

        if self.black_is_low:
            val_l, val_c, val_r = 1 - raw_l, 1 - raw_c, 1 - raw_r
        else:
            val_l, val_c, val_r = raw_l, raw_c, raw_r

        return {
            "left": val_l,
            "center": val_c,
            "right": val_r,
            "raw_left": raw_l,
            "raw_center": raw_c,
            "raw_right": raw_r,
        }

    def cleanup(self):
        if self.is_hardware:
            try:
                GPIO.cleanup([self.left_pin, self.center_pin, self.right_pin])
            except Exception:
                pass

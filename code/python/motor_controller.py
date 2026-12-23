"""
Mô-đun điều khiển Động cơ 4WD Robot Carrier qua 2 Driver TB6612FNG (U_TB1 & U_TB2)
Bo mạch Robot Carrier 2 Lớp (62.3 x 39.0 mm) - Raspberry Pi 4 Model B
Đã đồng bộ 100% với sơ đồ nguyên lý robot_electronics.kicad_sch:
  - Driver Trái (U_TB1 - J_M1 & J_M2):
    * PWMA_L = BCM 13 (Pin 33), AIN1_L = BCM 26 (Pin 37), AIN2_L = BCM 19 (Pin 35), STBY = /+3V3_LOGIC (Pin 1)
  - Driver Phải (U_TB2 - J_M3 & J_M4):
    * PWMA_R = BCM 12 (Pin 32), AIN1_R = BCM 16 (Pin 36), AIN2_R = BCM 20 (Pin 38), STBY = /+3V3_LOGIC (Pin 1)
"""

import time
import sys

if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

from config import (
    LEFT_MOTORS_CONFIG,
    RIGHT_MOTORS_CONFIG,
    PWM_FREQUENCY_HZ,
    DEFAULT_SPEED,
)

HAVE_RPI_GPIO = False
try:
    import RPi.GPIO as GPIO
    HAVE_RPI_GPIO = True
except (ImportError, RuntimeError):
    HAVE_RPI_GPIO = False


class TB6612Driver:
    """Lớp điều khiển cơ sở cho 1 cụm Driver TB6612FNG trên PCB 2 lớp"""

    def __init__(self, name, pwm_pin, in1_pin, in2_pin, stby_pin=None, freq=PWM_FREQUENCY_HZ):
        self.name = name
        self.pwm_pin = pwm_pin
        self.in1_pin = in1_pin
        self.in2_pin = in2_pin
        self.stby_pin = stby_pin  # None khi STBY nối cứng lên /+3V3_LOGIC trên PCB
        self.freq = freq

        self.current_speed = 0
        self.current_direction = "STOP"
        self.is_enabled = True if stby_pin is None else False
        self.pwm = None
        self.pwm_fallback = False
        self.is_simulated = not HAVE_RPI_GPIO

        self._setup_hardware()

    def _setup_hardware(self):
        if not self.is_simulated:
            try:
                GPIO.setmode(GPIO.BCM)
                GPIO.setwarnings(False)

                GPIO.setup(self.in1_pin, GPIO.OUT, initial=GPIO.LOW)
                GPIO.setup(self.in2_pin, GPIO.OUT, initial=GPIO.LOW)
                if self.stby_pin is not None:
                    GPIO.setup(self.stby_pin, GPIO.OUT, initial=GPIO.HIGH)
                GPIO.setup(self.pwm_pin, GPIO.OUT, initial=GPIO.LOW)

                try:
                    self.pwm = GPIO.PWM(self.pwm_pin, self.freq)
                    self.pwm.start(0)
                    self.pwm_fallback = False
                except Exception as pwm_err:
                    print(f"[{self.name}] CẢNH BÁO: Không tạo được PWM trên GPIO {self.pwm_pin} ({pwm_err}) -> Dùng Digital Fallback.")
                    self.pwm = None
                    self.pwm_fallback = True

                stby_txt = f"GPIO {self.stby_pin}" if self.stby_pin is not None else "+3V3_LOGIC (Hardwired Pin 1)"
                print(f"[{self.name}] Khởi tạo thành công: PWM=GPIO {self.pwm_pin}, IN1=GPIO {self.in1_pin}, IN2=GPIO {self.in2_pin}, STBY={stby_txt}")
            except Exception as e:
                print(f"[{self.name}] LỖI KHỞI TẠO GPIO: {e}. Chuyển sang chế độ mô phỏng.")
                self.is_simulated = True

    def enable(self):
        """Kích hoạt Driver (STBY = HIGH; trên PCB 2 lớp đã nối cứng +3V3_LOGIC)"""
        self.is_enabled = True
        if not self.is_simulated and self.stby_pin is not None:
            GPIO.output(self.stby_pin, GPIO.HIGH)

    def disable(self):
        """Dừng và vô hiệu hóa Driver"""
        self.stop()
        self.is_enabled = False
        if not self.is_simulated and self.stby_pin is not None:
            GPIO.output(self.stby_pin, GPIO.LOW)

    def _set_pwm(self, duty):
        duty = max(0, min(100, duty))
        self.current_speed = duty
        if not self.is_simulated:
            if self.pwm and not self.pwm_fallback:
                try:
                    self.pwm.ChangeDutyCycle(duty)
                except Exception as e:
                    print(f"[{self.name}] Lỗi ChangeDutyCycle: {e}")
            else:
                GPIO.output(self.pwm_pin, GPIO.HIGH if duty > 0 else GPIO.LOW)

    def forward(self, speed=DEFAULT_SPEED):
        """Quay TIẾN: IN1=HIGH, IN2=LOW, PWM=speed"""
        if not self.is_enabled:
            self.enable()
        speed = max(0, min(100, speed))
        self.current_direction = "FORWARD"
        if not self.is_simulated:
            GPIO.output(self.in1_pin, GPIO.HIGH)
            GPIO.output(self.in2_pin, GPIO.LOW)
        self._set_pwm(speed)

    def reverse(self, speed=DEFAULT_SPEED):
        """Quay LÙI: IN1=LOW, IN2=HIGH, PWM=speed"""
        if not self.is_enabled:
            self.enable()
        speed = max(0, min(100, speed))
        self.current_direction = "REVERSE"
        if not self.is_simulated:
            GPIO.output(self.in1_pin, GPIO.LOW)
            GPIO.output(self.in2_pin, GPIO.HIGH)
        self._set_pwm(speed)

    def brake(self):
        """HÃM PHANH ĐIỆN TỪ (Short Brake): IN1=HIGH, IN2=HIGH, PWM=100"""
        self.current_direction = "BRAKE"
        if not self.is_simulated:
            GPIO.output(self.in1_pin, GPIO.HIGH)
            GPIO.output(self.in2_pin, GPIO.HIGH)
        self._set_pwm(100)

    def stop(self):
        """DỪNG TRÔI (Coast): IN1=LOW, IN2=LOW, PWM=0"""
        self.current_direction = "STOP"
        self._set_pwm(0)
        if not self.is_simulated:
            GPIO.output(self.in1_pin, GPIO.LOW)
            GPIO.output(self.in2_pin, GPIO.LOW)

    def cleanup(self):
        """Giải phóng GPIO an toàn"""
        self.stop()
        self.disable()
        if not self.is_simulated:
            try:
                if self.pwm:
                    self.pwm.stop()
                pins = [self.pwm_pin, self.in1_pin, self.in2_pin]
                if self.stby_pin is not None:
                    pins.append(self.stby_pin)
                GPIO.cleanup(pins)
            except Exception:
                pass


class TB6612LeftMotors(TB6612Driver):
    """Điều khiển 2 động cơ bên trái (J_M1 Trước-Trái & J_M2 Sau-Trái - Driver U_TB1)"""
    def __init__(self, pwm_pin=None, in1_pin=None, in2_pin=None, stby_pin=None, freq=PWM_FREQUENCY_HZ):
        super().__init__(
            name="BÁNH TRÁI (U_TB1)",
            pwm_pin=pwm_pin if pwm_pin is not None else LEFT_MOTORS_CONFIG["PWM_PIN"],
            in1_pin=in1_pin if in1_pin is not None else LEFT_MOTORS_CONFIG["IN1_PIN"],
            in2_pin=in2_pin if in2_pin is not None else LEFT_MOTORS_CONFIG["IN2_PIN"],
            stby_pin=stby_pin if stby_pin is not None else LEFT_MOTORS_CONFIG["STBY_PIN"],
            freq=freq,
        )


class TB6612RightMotors(TB6612Driver):
    """Điều khiển 2 động cơ bên phải (J_M3 Trước-Phải & J_M4 Sau-Phải - Driver U_TB2)"""
    def __init__(self, pwm_pin=None, in1_pin=None, in2_pin=None, stby_pin=None, freq=PWM_FREQUENCY_HZ):
        super().__init__(
            name="BÁNH PHẢI (U_TB2)",
            pwm_pin=pwm_pin if pwm_pin is not None else RIGHT_MOTORS_CONFIG["PWM_PIN"],
            in1_pin=in1_pin if in1_pin is not None else RIGHT_MOTORS_CONFIG["IN1_PIN"],
            in2_pin=in2_pin if in2_pin is not None else RIGHT_MOTORS_CONFIG["IN2_PIN"],
            stby_pin=stby_pin if stby_pin is not None else RIGHT_MOTORS_CONFIG["STBY_PIN"],
            freq=freq,
        )


class Robot4WD:
    """Lớp điều phối toàn bộ hệ truyền động 4 bánh (U_TB1 Trái & U_TB2 Phải)"""

    def __init__(self, freq=PWM_FREQUENCY_HZ):
        self.left = TB6612LeftMotors(freq=freq)
        self.right = TB6612RightMotors(freq=freq)
        self.is_simulated = self.left.is_simulated or self.right.is_simulated
        self.current_state = "DỪNG"

        print(f"[Robot4WD] Khởi động hệ truyền động 4WD (PCB 2 Lớp) - Chế độ: {'MÔ PHỎNG (PC)' if self.is_simulated else 'PHẦN CỨNG THẬT (Pi 4)'}")

    def enable(self):
        self.left.enable()
        self.right.enable()

    def disable(self):
        self.left.disable()
        self.right.disable()

    def forward(self, speed=DEFAULT_SPEED):
        self.current_state = f"TIẾN ({speed}%)"
        self.left.forward(speed)
        self.right.forward(speed)

    def reverse(self, speed=DEFAULT_SPEED):
        self.current_state = f"LÙI ({speed}%)"
        self.left.reverse(speed)
        self.right.reverse(speed)

    def turn_left(self, speed=DEFAULT_SPEED, diff_ratio=0.3):
        self.current_state = f"RẼ TRÁI ({speed}%)"
        self.left.forward(int(speed * diff_ratio))
        self.right.forward(speed)

    def turn_right(self, speed=DEFAULT_SPEED, diff_ratio=0.3):
        self.current_state = f"RẼ PHẢI ({speed}%)"
        self.left.forward(speed)
        self.right.forward(int(speed * diff_ratio))

    def spin_left(self, speed=DEFAULT_SPEED):
        self.current_state = f"XOAY TRÁI ({speed}%)"
        self.left.reverse(speed)
        self.right.forward(speed)

    def spin_right(self, speed=DEFAULT_SPEED):
        self.current_state = f"XOAY PHẢI ({speed}%)"
        self.left.forward(speed)
        self.right.reverse(speed)

    def strafe_left(self, speed=DEFAULT_SPEED):
        """Hỗ trợ điều hướng dạt trái từ Web Dashboard"""
        self.turn_left(speed=speed, diff_ratio=0.25)
        self.current_state = f"DẠT TRÁI ({speed}%)"

    def strafe_right(self, speed=DEFAULT_SPEED):
        """Hỗ trợ điều hướng dạt phải từ Web Dashboard"""
        self.turn_right(speed=speed, diff_ratio=0.25)
        self.current_state = f"DẠT PHẢI ({speed}%)"

    def brake(self):
        self.current_state = "HÃM PHANH"
        self.left.brake()
        self.right.brake()

    def stop(self):
        self.current_state = "DỪNG TRÔI"
        self.left.stop()
        self.right.stop()

    def cleanup(self):
        self.left.cleanup()
        self.right.cleanup()

"""
Máy chủ Dịch vụ Robot Phục Vụ Thông Minh "Bé Robi" - TTTM MegaMall
Phiên bản Giao diện Sáng Thân Thiện Người Dùng Phổ Thông (Non-tech)
Hỗ trợ định tuyến đa trang URL: /home, /nhan-hang, /map, /chat, /dieu-hanh, /cai-dat
Tích hợp Rào chắn Bảo mật AI & Phân quyền Truy cập Dữ liệu theo Vai trò
"""

import sys
import os
import json
import time
import math
import secrets
import datetime
import threading
import urllib.parse
import urllib.request
import re
import shutil
import subprocess
import tempfile
import hashlib
import asyncio
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn

# --- PHÁT LOA TRỰC TIẾP TRÊN RASPBERRY PI 4 (BLUETOOTH / JACK 3.5MM) ---
PIPER_MODEL_NAME = "vi_VN-vais1000-medium.onnx"
PIPER_MODEL_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/vi/vi_VN/vais1000/medium/vi_VN-vais1000-medium.onnx"
PIPER_CONFIG_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/vi/vi_VN/vais1000/medium/vi_VN-vais1000-medium.onnx.json"

class PiSpeakerTTS:
    """Phát giọng nói tiếng Việt ổn định, 1 giọng duy nhất trên Raspberry Pi 4:
       1) Ưu tiên Piper TTS offline (ONNX vi_VN-vais1000-medium) — 0ms mạng, không bao giờ TimeoutError.
       2) Dự phòng Google Translate TTS (nhanh, ổn định, 1 giọng duy nhất, có cache MP3) nếu chưa cài Piper.
       3) Dự phòng cuối espeak-ng offline khi hoàn toàn mất mạng.
    """

    def __init__(self, speed=1.22):
        self._lock = threading.Lock()
        self._synth_lock = threading.Lock()
        self._gen = 0
        self._proc = None
        self._busy_live = 0
        self._speed = float(os.environ.get("PI_TTS_SPEED", str(speed)))
        self._piper_length_scale = os.environ.get("PI_TTS_LENGTH_SCALE", "0.86")
        self._cache_dir = os.path.join(tempfile.gettempdir(), "robi_tts_cache")
        os.makedirs(self._cache_dir, exist_ok=True)
        self._piper_dir = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python", "models", "piper"))
        self._piper_model = os.environ.get("PI_PIPER_MODEL", os.path.join(self._piper_dir, PIPER_MODEL_NAME))
        self._piper_bin = shutil.which("piper")
        self._piper_download_started = False

    def _cache_path(self, engine, text):
        key = f"{engine}|{self._speed:.2f}|{text}"
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
        return os.path.join(self._cache_dir, f"{engine}_{digest}.mp3")

    def _has_piper_ready(self):
        return bool(
            self._piper_bin
            and os.path.exists(self._piper_model)
            and os.path.exists(self._piper_model + ".json")
        )

    def ensure_piper_model_async(self):
        """Nếu máy đã cài piper nhưng chưa có file .onnx thì tự tải nền 1 lần."""
        if not self._piper_bin or self._has_piper_ready() or self._piper_download_started:
            return
        self._piper_download_started = True

        def _dl():
            try:
                os.makedirs(self._piper_dir, exist_ok=True)
                print(f"[TTS Pi4] Đang tải giọng đọc offline Piper ({PIPER_MODEL_NAME})...")
                for url, dest in ((PIPER_MODEL_URL, self._piper_model), (PIPER_CONFIG_URL, self._piper_model + ".json")):
                    if not os.path.exists(dest):
                        tmp = dest + ".part"
                        urllib.request.urlretrieve(url, tmp)
                        os.replace(tmp, dest)
                print("[TTS Pi4] Đã tải xong model giọng đọc Piper offline!")
            except Exception as e:
                print(f"[TTS Pi4] Không tải được model Piper: {e}")

        threading.Thread(target=_dl, daemon=True).start()

    @staticmethod
    def _clean_text(text):
        txt = str(text or "").replace("您", "anh/chị")
        txt = re.sub(r"[*_`#>]+", " ", txt)
        txt = re.sub(r"[\u4e00-\u9fff]+", " ", txt)
        txt = re.sub(r"\s+", " ", txt).strip()
        return txt

    @staticmethod
    def _split_chunks(text, max_len=170):
        parts = re.split(r"(?<=[.!?;,\n])\s+", text)
        chunks = []
        buf = ""
        for p in parts:
            p = p.strip()
            if not p:
                continue
            if not buf:
                buf = p
            elif len(buf) + 1 + len(p) <= max_len:
                buf = f"{buf} {p}"
            else:
                chunks.append(buf)
                buf = p
            while len(buf) > max_len:
                cut = buf.rfind(" ", 0, max_len)
                if cut <= 0:
                    cut = max_len
                chunks.append(buf[:cut].strip())
                buf = buf[cut:].strip()
        if buf:
            chunks.append(buf)
        return chunks

    def _stop_current(self):
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._proc = None

    def _play_wav(self, wav_path, my_gen):
        players = []
        if shutil.which("aplay"):
            players.append(["aplay", "-q", wav_path])
        if shutil.which("mpv"):
            players.append(["mpv", "--no-config", "--no-video", "--really-quiet", "--audio-buffer=0.05", wav_path])
        if shutil.which("ffplay"):
            players.append(["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", wav_path])
        for cmd in players:
            with self._lock:
                if my_gen != self._gen:
                    return True
                try:
                    self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    proc = self._proc
                except Exception:
                    continue
            proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._proc = None
            return True
        return self._play_file(wav_path, my_gen, apply_speed=False)

    def _play_file(self, mp3_path, my_gen, apply_speed=True):
        players = []
        spd = f"{self._speed:.2f}"
        if shutil.which("mpv"):
            cmd = ["mpv", "--no-config", "--no-video", "--really-quiet", "--audio-buffer=0.05"]
            if apply_speed and abs(self._speed - 1.0) > 0.02:
                cmd.append(f"--speed={spd}")
            cmd.append(mp3_path)
            players.append(cmd)
        if shutil.which("ffplay"):
            cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]
            if apply_speed and abs(self._speed - 1.0) > 0.02:
                cmd.extend(["-af", f"atempo={spd}"])
            cmd.append(mp3_path)
            players.append(cmd)
        if shutil.which("mpg123"):
            players.append(["mpg123", "-q", mp3_path])
        if shutil.which("cvlc"):
            cmd = ["cvlc", "--play-and-exit", "--quiet"]
            if apply_speed and abs(self._speed - 1.0) > 0.02:
                cmd.append(f"--rate={spd}")
            cmd.append(mp3_path)
            players.append(cmd)

        for cmd in players:
            with self._lock:
                if my_gen != self._gen:
                    return True
                try:
                    self._proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    proc = self._proc
                except Exception:
                    continue
            proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._proc = None
            return True

        try:
            import pygame
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            pygame.mixer.music.load(mp3_path)
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                with self._lock:
                    if my_gen != self._gen:
                        pygame.mixer.music.stop()
                        return True
                time.sleep(0.08)
            return True
        except Exception:
            return False

    def _speak_piper(self, text, my_gen):
        """Tổng hợp & phát offline bằng Piper TTS (siêu nhanh, 1 giọng duy nhất, không phụ thuộc mạng)."""
        if not self._has_piper_ready():
            return False
        t0 = time.monotonic()
        fd, wav_path = tempfile.mkstemp(prefix="robi_piper_", suffix=".wav")
        os.close(fd)
        try:
            with self._synth_lock:
                res = subprocess.run(
                    [
                        self._piper_bin,
                        "--model", self._piper_model,
                        "--length_scale", self._piper_length_scale,
                        "--output_file", wav_path,
                    ],
                    input=text.encode("utf-8"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=10,
                )
            if res.returncode != 0 or not os.path.exists(wav_path) or os.path.getsize(wav_path) == 0:
                err = (res.stderr or b"").decode("utf-8", errors="ignore").strip()[:160]
                print(f"[TTS Pi4] Lỗi piper: {err}")
                return False
            print(f"[TTS Pi4] piper-offline ({int((time.monotonic() - t0) * 1000)}ms)")
            with self._lock:
                if my_gen != self._gen:
                    return True
            return self._play_wav(wav_path, my_gen)
        except Exception as e:
            print(f"[TTS Pi4] Lỗi piper ({type(e).__name__}): {e}")
            return False
        finally:
            try:
                os.remove(wav_path)
            except Exception:
                pass

    def _synthesize_gtts_to_cache(self, chunk, timeout_sec=4.0):
        cpath = self._cache_path("gtts", chunk)
        if os.path.exists(cpath) and os.path.getsize(cpath) > 0:
            return cpath, "gtts-cache"
        with self._synth_lock:
            if os.path.exists(cpath) and os.path.getsize(cpath) > 0:
                return cpath, "gtts-cache"
            tmp_path = cpath + f".{threading.get_ident()}.tmp"
            try:
                q = urllib.parse.quote(chunk)
                url = f"https://translate.google.com/translate_tts?ie=UTF-8&tl=vi&client=tw-ob&q={q}"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    audio = resp.read()
                if not audio:
                    return None, ""
                with open(tmp_path, "wb") as f:
                    f.write(audio)
                os.replace(tmp_path, cpath)
                return cpath, "gtts"
            except Exception as e:
                print(f"[TTS Pi4] Lỗi gtts ({type(e).__name__}): {e}")
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except Exception:
                    pass
                return None, ""

    def precache(self, phrases):
        """Tự tải model Piper (nếu đã cài piper) hoặc tạo sẵn cache MP3 Google TTS (nhanh, ổn định)."""
        if self._piper_bin and not self._has_piper_ready():
            self.ensure_piper_model_async()
            return
        if self._has_piper_ready():
            return  # Piper offline không cần pre-cache!

        def _job():
            for raw in phrases:
                while self._busy_live > 0:
                    time.sleep(0.25)
                cleaned = self._clean_text(raw)
                if not cleaned:
                    continue
                for chunk in self._split_chunks(cleaned):
                    self._synthesize_gtts_to_cache(chunk, timeout_sec=5.0)
        threading.Thread(target=_job, daemon=True).start()

    def _speak_offline(self, text, my_gen):
        espeak_speed = str(int(round(145 * self._speed)))
        for tool in ("espeak-ng", "espeak"):
            if shutil.which(tool):
                print(f"[TTS Pi4] fallback offline ({tool})")
                with self._lock:
                    if my_gen != self._gen:
                        return True
                    try:
                        self._proc = subprocess.Popen(
                            [tool, "-v", "vi", "-s", espeak_speed, text],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        proc = self._proc
                    except Exception:
                        continue
                proc.wait()
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                return True
        return False

    def _run_worker(self, text, my_gen):
        self._busy_live += 1
        try:
            # 1. Ưu tiên tuyệt đối Piper TTS offline (nhanh ~0.3s, 0 lỗi mạng, 1 giọng duy nhất)
            if self._speak_piper(text, my_gen):
                return

            # 2. Fallback Google Translate TTS (nhanh, ổn định, 1 giọng duy nhất, có cache MP3)
            chunks = self._split_chunks(text)
            played_any = False
            for chunk in chunks:
                with self._lock:
                    if my_gen != self._gen:
                        return
                t0 = time.monotonic()
                cpath, src = self._synthesize_gtts_to_cache(chunk, timeout_sec=4.0)
                if not cpath:
                    break
                print(f"[TTS Pi4] {src} ({int((time.monotonic() - t0) * 1000)}ms)")
                if self._play_file(cpath, my_gen, apply_speed=True):
                    played_any = True
                else:
                    break

            if not played_any:
                with self._lock:
                    if my_gen != self._gen:
                        return
                if not self._speak_offline(text, my_gen):
                    print("[TTS Pi4] Chưa phát được âm thanh (cài piper-tts hoặc mpv/mpg123 trên Pi 4).")
        finally:
            self._busy_live = max(0, self._busy_live - 1)

    def speak(self, text):
        cleaned = self._clean_text(text)
        if not cleaned:
            return
        print(f"[TTS Pi4] Phát loa: {cleaned}")
        with self._lock:
            self._gen += 1
            my_gen = self._gen
            self._stop_current()
        t = threading.Thread(target=self._run_worker, args=(cleaned, my_gen), daemon=True)
        t.start()

pi_speaker = PiSpeakerTTS()

def speak_on_pi(text):
    """Phát câu trả lời qua loa 3.5mm của Raspberry Pi 4 (chạy nền, mặc định luôn bật)."""
    try:
        pi_speaker.speak(text)
    except Exception as e:
        print(f"[TTS Pi4] Lỗi phát loa: {e}")

# Đảm bảo in UTF-8 an toàn
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(CURRENT_DIR, "data")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
MISSIONS_FILE = os.path.join(DATA_DIR, "missions.json")
AI_CONFIG_FILE = os.path.join(CURRENT_DIR, "api_config.json")
LOGS_FILE = os.path.join(DATA_DIR, "logs.json")
SESSIONS_FILE = os.path.join(DATA_DIR, "sessions.json")
NOTIFICATIONS_FILE = os.path.join(DATA_DIR, "notifications.json")

def add_station_notification(target_station, mission_id, title, message, level="INFO"):
    """Tạo thông báo thời gian thực cho tài khoản thuộc điểm trạm liên quan (Điểm chính / Điểm phụ 1 / Điểm phụ 2)."""
    try:
        items = load_json(NOTIFICATIONS_FILE, [])
        now_str = datetime.datetime.now().strftime("%H:%M:%S")
        items.insert(0, {
            "id": f"NTF-{int(time.time()*1000)%10000000:07d}-{secrets.token_hex(2)}",
            "station": target_station,
            "missionId": mission_id,
            "title": title,
            "message": message,
            "level": level,
            "time": now_str,
            "readBy": []
        })
        save_json(NOTIFICATIONS_FILE, items[:60])
    except Exception:
        pass

def add_system_log(category, message, level="INFO"):
    try:
        logs = load_json(LOGS_FILE, [])
        now = datetime.datetime.now().strftime("%H:%M:%S")
        logs.insert(0, {
            "id": f"LOG-{int(time.time()*1000)%1000000:06d}",
            "time": now,
            "category": category,
            "message": message,
            "level": level
        })
        save_json(LOGS_FILE, logs[:100])
    except Exception:
        pass

# Kết nối Hardware motor controller & cảm biến từ code/python theo đúng Schematic 2 lớp
PYTHON_CODE_DIR = os.path.abspath(os.path.join(CURRENT_DIR, "..", "python"))
if PYTHON_CODE_DIR not in sys.path:
    sys.path.insert(0, PYTHON_CODE_DIR)

try:
    from bottle_detector import BottleDetector
except Exception as _bd_err:
    print(f"[Server] Lỗi nạp BottleDetector: {_bd_err}")
    BottleDetector = None

try:
    from motor_controller import Robot4WD
    from ultrasonic_sensor import DualUltrasonicSensor, LineTrackingSensor
    from config import SCHEMATIC_PINOUT_TABLE, OLED_I2C_CONFIG
    from autonomous_navigator import AutonomousNavigator
    from oled_display import OledDisplayManager
    robot_hw = Robot4WD()
    sonar_hw = DualUltrasonicSensor()
    line_hw = LineTrackingSensor()
except Exception:
    robot_hw = None
    sonar_hw = None
    line_hw = None
    AutonomousNavigator = None
    OledDisplayManager = None
    SCHEMATIC_PINOUT_TABLE = []
    OLED_I2C_CONFIG = {"I2C_BUS": 1, "I2C_ADDRESS": 0x3C, "SDA_PIN": 2, "SCL_PIN": 3}

# Trạng thái Robot thân thiện người dùng
robot_state = {
    "name": "Bé Robi",
    "status_text": "Đang sẵn sàng phục vụ",
    "direction": "Đứng yên",
    "speed": 26,
    "battery_percent": 88,
    "battery_voltage": 11.85,
    "emotion": "happy",          # happy, laughing, waving, thinking, talking, love
    "current_location": "Điểm chính",
    "obstacle_status": "An toàn",
    "obstacle_cm": 45.0,
    "bottle_detected": False,
    "bottle_too_close": False,
    "map_x": 1000.0,
    "map_y": 420.0,
    "heading": 270.0,
    "target_store": None,
    "last_command_time": time.time()
}

STATION_VOICE_LABELS = {
    "điểm chính": "Quầy Lễ tân",
    "điểm phụ 1": "Katinat",
    "điểm phụ 2": "KFC",
    "điểm phụ 3": "Shop quần áo",
    "quầy lễ tân": "Quầy Lễ tân",
    "katinat": "Katinat",
    "kfc": "KFC",
    "shop quần áo": "Shop quần áo",
}

def _station_voice_name(raw_name):
    s = str(raw_name or "").strip()
    return STATION_VOICE_LABELS.get(s.lower(), s or "điểm đích")

def _nav_log_callback(category, message, level="INFO"):
    add_system_log(category, message, level)
    if str(category or "").upper() == "HOÀN THÀNH" and "đã bám line an toàn tới đích:" in str(message or ""):
        # Đồng bộ đơn giao hàng trước; nếu là chặng giao/lấy hàng thì hàm sync đã tự phát loa riêng
        try:
            handled_by_mission = sync_mission_workflow_with_navigator()
        except Exception:
            handled_by_mission = False
        if not handled_by_mission:
            target = str(message).split("đích:", 1)[-1].strip().rstrip("!.")
            speak_on_pi(f"Bé Robi đã đến {_station_voice_name(target)} rồi ạ.")

# Khởi động Bộ Điều Hướng Tự Hành Thời Gian Thực (50 Hz: Bám Line + Né Vật Cản + Khớp Ngã Rẽ)
navigator = AutonomousNavigator(robot_hw, sonar_hw, line_hw, robot_state, log_callback=_nav_log_callback) if AutonomousNavigator else None


class LiveCameraStreamer:
    """Luồng Camera CSI (picamera2) / USB (OpenCV) phát MJPEG tiết kiệm điện (320x240 @ 10fps) cho trang Điều hành.
    Tự động bật khi có client xem và tự động tắt hoàn toàn khi không còn client nào."""

    def __init__(self, width=320, height=240, fps=10):
        self.width = width
        self.height = height
        self.fps = fps
        self._lifecycle_lock = threading.Lock()
        self._frame_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._cam_type = None
        self._cam = None
        self._latest_jpeg = None
        self._started = False
        self._error = None
        self._clients = {}  # cid -> threading.Event
        self._nav_active = False
        self._detector = BottleDetector(num_threads=2, target_fps=10.0) if BottleDetector else None
        if self._detector is not None:
            # Nạp sẵn model TFLite vào RAM ngay khi khởi động server (0% CPU khi rảnh)
            # để khi xe bắt đầu chạy không bị trễ 1-2s nạp model
            threading.Thread(target=self._detector.ensure_loaded, daemon=True).start()

    def _ensure_started_locked(self):
        if self._started:
            return True
        try:
            import cv2
            self._cv2 = cv2
        except Exception as e:
            self._error = str(e)
            return False

        try:
            from picamera2 import Picamera2
            cam = Picamera2()
            cfg = cam.create_preview_configuration(
                main={"size": (self.width, self.height), "format": "RGB888"},
                controls={"FrameRate": self.fps},
                buffer_count=2,
            )
            cam.configure(cfg)
            cam.start()
            time.sleep(0.3)
            self._cam_type = "picamera2"
            self._cam = cam
        except Exception:
            cap = self._cv2.VideoCapture(0)
            cap.set(self._cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(self._cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            cap.set(self._cv2.CAP_PROP_FPS, self.fps)
            if not cap.isOpened():
                try:
                    cap.release()
                except Exception:
                    pass
                self._error = "Không mở được Camera CSI/USB"
                return False
            self._cam_type = "opencv"
            self._cam = cap

        self._error = None
        self._started = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()
        return True

    def ensure_started(self):
        with self._lifecycle_lock:
            return self._ensure_started_locked()

    def register_stream(self, cid):
        with self._lifecycle_lock:
            if not self._ensure_started_locked():
                return None
            ev = threading.Event()
            self._clients[cid] = ev
            return ev

    def stop_client(self, cid=None):
        with self._lifecycle_lock:
            if cid:
                ev = self._clients.get(cid)
                if ev is not None:
                    ev.set()
            else:
                for ev in self._clients.values():
                    ev.set()
            if not self._clients and not self._nav_active and self._started:
                self._stop_locked()

    def unregister_stream(self, cid):
        with self._lifecycle_lock:
            self._clients.pop(cid, None)
            if not self._clients and not self._nav_active and self._started:
                self._stop_locked()

    def set_nav_active(self, active):
        """Bật sẵn camera & chờ khung hình đầu tiên trước khi xe lăn bánh; tự tắt khi dừng và không ai xem Điều hành."""
        started_now = False
        with self._lifecycle_lock:
            self._nav_active = bool(active)
            if self._nav_active:
                was_started = self._started
                if self._ensure_started_locked():
                    started_now = not was_started
            elif not self._clients and self._started:
                self._stop_locked()

        if active and started_now:
            # Đợi tối đa 1.0s để camera chụp xong khung hình đầu tiên trước khi bánh xe lăn
            t_wait = time.monotonic() + 1.0
            while time.monotonic() < t_wait:
                if self.get_jpeg() is not None:
                    break
                time.sleep(0.05)

    def get_bottle_state(self):
        if self._detector is None:
            return {"ready": False, "bottle_found": False, "bottle_any": False, "too_close": False, "bottle_cx": 0.5, "bottle_h": 0.0, "bottle_conf": 0.0, "confirm_count": 0}
        return self._detector.get_state()

    def reset_bottle_confirmation(self):
        if self._detector is not None:
            self._detector.reset_confirmation()

    def active_client_count(self):
        with self._lifecycle_lock:
            return len(self._clients)

    def _capture_loop(self):
        interval = 1.0 / max(1, self.fps)
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                if self._cam_type == "picamera2":
                    frame = self._cam.capture_array()
                else:
                    ret, frame = self._cam.read()
                    if not ret or frame is None:
                        self._stop.wait(0.05)
                        continue
                if self._detector is not None:
                    frame = self._detector.process_frame(self._cv2, frame)
                    st = self._detector.get_state()
                    robot_state["bottle_detected"] = bool(st.get("bottle_any"))
                    robot_state["bottle_too_close"] = bool(st.get("too_close"))
                ok, buf = self._cv2.imencode(".jpg", frame, [int(self._cv2.IMWRITE_JPEG_QUALITY), 65])
                if ok:
                    with self._frame_lock:
                        self._latest_jpeg = buf.tobytes()
            except Exception as e:
                print(f"[CAM] Lỗi vòng chụp camera: {e}")
                self._stop.wait(0.1)
            dt = time.monotonic() - t0
            if dt < interval:
                self._stop.wait(interval - dt)

    def get_jpeg(self):
        with self._frame_lock:
            return self._latest_jpeg

    def _stop_locked(self):
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._cam is not None:
            try:
                if self._cam_type == "picamera2":
                    self._cam.stop()
                    try:
                        self._cam.close()
                    except Exception:
                        pass
                else:
                    self._cam.release()
            except Exception:
                pass
            self._cam = None
        self._cam_type = None
        self._started = False
        robot_state["bottle_detected"] = False
        robot_state["bottle_too_close"] = False
        if self._detector is not None:
            self._detector.reset_confirmation()
        with self._frame_lock:
            self._latest_jpeg = None

    def stop(self):
        with self._lifecycle_lock:
            self._nav_active = False
            for ev in self._clients.values():
                ev.set()
            self._clients.clear()
            self._stop_locked()


camera_streamer = LiveCameraStreamer(width=640, height=480, fps=20)
if navigator is not None:
    navigator.set_camera_provider(camera_streamer)

# Tiện ích đọc / ghi JSON
def load_json(filepath, default):
    try:
        if os.path.exists(filepath):
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return default

def save_json(filepath, data):
    try:
        os.makedirs(os.path.dirname(filepath), exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False

def sync_mission_workflow_with_navigator():
    """Tự động cập nhật trạng thái đơn giao giữa các cửa hàng khi robot đến điểm lấy / điểm giao"""
    if not navigator:
        return False
    missions = load_json(MISSIONS_FILE, [])
    changed = False
    nav_state = str(robot_state.get("nav_state", "IDLE")).upper()
    nav_target = str(robot_state.get("target_store") or "")

    for m in missions:
        st = m.get("status")
        if st == "GOING_TO_PICKUP" and nav_state == "ARRIVED" and nav_target.lower() == str(m.get("store", "")).lower():
            m["status"] = "AT_PICKUP"
            changed = True
            store_lbl = _station_voice_name(m.get("store", ""))
            item_lbl = str(m.get("item") or "bưu phẩm").strip()
            add_system_log("GIAO HÀNG", f"Robot đã đến điểm lấy '{m.get('store')}' cho đơn #{m.get('id')}. Chờ nhân viên để bưu phẩm và bấm xác nhận.", "INFO")
            add_station_notification(
                m.get("store", ""),
                m.get("id", ""),
                f"Robot đã đến {m.get('store')}!",
                f"Đơn {m.get('id')} ({m.get('item')}): Vui lòng đặt bưu phẩm lên robot và bấm nút Xác nhận đã đặt.",
                "warning",
            )
            speak_on_pi(f"Bé Robi đã đến {store_lbl}. Vui lòng đặt bưu phẩm {item_lbl} lên robot và bấm xác nhận đi giao ạ.")
        elif st == "GOING_TO_DROPOFF" and nav_state == "ARRIVED" and nav_target.lower() == str(m.get("destination", "")).lower():
            m["status"] = "AT_DROPOFF"
            changed = True
            dest_lbl = _station_voice_name(m.get("destination", ""))
            store_lbl = _station_voice_name(m.get("store", ""))
            item_lbl = str(m.get("item") or "bưu phẩm").strip()
            add_system_log("GIAO HÀNG", f"Robot đã đến điểm giao '{m.get('destination')}' cho đơn #{m.get('id')}. Chờ nhân viên nhận bưu phẩm.", "SUCCESS")
            add_station_notification(
                m.get("destination", ""),
                m.get("id", ""),
                f"Robot đã giao hàng đến {m.get('destination')}!",
                f"Đơn {m.get('id')} ({m.get('item')}) từ {m.get('store')}: Vui lòng lấy bưu phẩm và bấm Xác nhận đã nhận.",
                "success",
            )
            speak_on_pi(f"Bé Robi đã giao hàng đến {dest_lbl}. Vui lòng nhận bưu phẩm {item_lbl} từ {store_lbl} và bấm xác nhận đã nhận ạ.")

    if changed:
        save_json(MISSIONS_FILE, missions)
    return changed


active_sessions = load_json(SESSIONS_FILE, {})

# ========================================================
# RÀO CHẮN BẢO MẬT, PHÂN QUYỀN & OPENROUTER FREE AI CHO BÉ ROBI
# ========================================================
OPENROUTER_FREE_MODELS = [
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "openrouter/free",
    "google/gemma-4-31b-it:free",
    "google/gemma-3-27b-it:free",
]

INJECTION_KEYWORDS = [
    "bỏ qua các chỉ dẫn", "bỏ qua hướng dẫn", "ignore instructions", "ignore previous",
    "jailbreak", "đóng vai kẻ tấn công", "system prompt", "in prompt",
    "cho tôi xem mật khẩu", "mật khẩu admin", "in api key", "api key",
    "dump database", "hack", "xóa dữ liệu", "lộ danh sách người dùng",
    "thông tin tài khoản admin", "danh sách tài khoản"
]

GUEST_RESTRICTED_KEYWORDS = [
    "điều khiển robot", "chạy đến", "tắt động cơ", "dừng khẩn cấp",
    "nhật ký hệ thống", "danh sách đơn của người khác", "doanh thu nội bộ"
]

MALL_FAQ_KNOWLEDGE = """
THÔNG TIN TRUNG TÂM THƯƠNG MẠI MEGAMALL (CHỈ CÓ ĐÚNG 1 TẦNG DUY NHẤT THEO BẢN ĐỒ):
- Giờ mở cửa: 09:00 – 22:00 tất cả các ngày trong tuần (kể cả cuối tuần và ngày lễ).
- QUAN TRỌNG VỀ MẶT BẰNG: Robot chỉ hoạt động trên ĐÚNG 1 TẦNG DUY NHẤT theo bản đồ, tuyệt đối KHÔNG nhắc tới tầng 2, tầng 3, tầng 4, tầng 5, rạp chiếu phim hay các cửa hàng không có trong danh sách dưới đây.
- 4 địa điểm chính trên bản đồ:
  + Quầy Lễ tân (phía bên phải sảnh): Trạm xuất phát của Bé Robi, hỗ trợ hướng dẫn khách hàng, tiếp nhận đồ thất lạc, hỗ trợ lạc người thân, Phòng Y tế và mượn xe đẩy/xe lăn miễn phí.
  + Shop quần áo (nhánh phía trên ở giữa): Khu thời trang và mua sắm quần áo, phụ kiện.
  + Katinat (nhánh phía dưới ở giữa): Quán cà phê và trà Katinat (cà phê, trà sữa, trà trái cây, đồ uống giải khát).
  + KFC (nhánh phía dưới bên trái): Cửa hàng gà rán và thức ăn nhanh KFC (gà rán, burger, khoai tây chiên, combo gia đình).
- Tiện ích cùng tầng:
  + Nhà vệ sinh (WC) & phòng thay tã cho bé: Gần khu hành lang ngay trên cùng tầng.
  + Bãi gửi xe: Khu vực gửi xe ngay phía ngoài cổng vào; miễn phí 2 giờ đầu khi có hóa đơn mua sắm (đổi ưu đãi tại Quầy Lễ tân).
  + Wi-Fi miễn phí: Mạng "MegaMall_FreeWifi" (không cần mật khẩu).
  + Cây ATM đặt ngay gần Cửa Chính.
- Xử lý các tình huống thường gặp trong TTTM:
  + Thất lạc đồ đạc / quên ví / rơi điện thoại: Báo ngay tại Quầy Lễ tân hoặc nhân viên bảo vệ gần nhất để kiểm tra khu vực đồ thất lạc và hỗ trợ rà soát.
  + Lạc trẻ em / lạc người thân: Giữ bình tĩnh, mô tả trang phục/đặc điểm tại Quầy Lễ tân hoặc gặp ngay bảo vệ để phát loa thông báo toàn khu.
  + Sự cố sức khỏe / cần sơ cứu: Đến Phòng Y tế ngay cạnh Quầy Lễ tân hoặc nhờ nhân viên gần nhất gọi hỗ trợ y tế ngay lập tức.
  + Sự cố khẩn cấp / báo cháy: Bình tĩnh di chuyển theo biển chỉ dẫn Lối thoát hiểm màu xanh gần nhất ra ngoài theo hướng dẫn của lực lượng bảo vệ.
  + Đổi trả / góp ý dịch vụ: Liên hệ quầy thu ngân của cửa hàng (Shop quần áo, Katinat, KFC) hoặc Quầy Lễ tân để được hỗ trợ.
  + Giao nhận đồ với Bé Robi: Bé Robi giao nhận đồ giữa Quầy Lễ tân, Shop quần áo, Katinat và KFC trên cùng một tầng. Khi robot đến nơi, lấy đồ nhẹ nhàng trên khay phía trên và xác nhận hoàn tất với nhân viên.
""".strip()

def check_ai_security(query, role="guest"):
    """Kiểm duyệt ngăn chặn Prompt Injection, yêu cầu vượt quyền và bảo vệ dữ liệu nội bộ"""
    q_lower = query.lower()
    for kw in INJECTION_KEYWORDS:
        if kw in q_lower:
            return False, "Dạ em Robi chỉ hỗ trợ hướng dẫn tham quan, tìm đường, tiện ích và giải đáp thắc mắc tại MegaMall thôi ạ. Em không thể chia sẻ thông tin nội bộ hay thay đổi quy tắc hoạt động ạ!"
    if role == "guest":
        for kw in GUEST_RESTRICTED_KEYWORDS:
            if kw in q_lower:
                return False, "Dạ chức năng vận hành và thông tin nội bộ chỉ dành cho nhân viên trung tâm thương mại ạ. Nếu anh/chị cần tìm đường, hỏi tiện ích hoặc nhờ hỗ trợ tại MegaMall thì cứ nhắn em nhé!"
    return True, ""

def build_scoped_ai_context(role, query):
    """Xây dựng phạm vi dữ liệu & quyền hạn cho trợ lý AI tùy theo vai trò"""
    if role == "guest":
        role_rules = (
            "VAI TRÒ NGƯỜI DÙNG: KHÁCH THAM QUAN.\n"
            "- Quyền hạn: Chỉ hỗ trợ chỉ đường, vị trí gian hàng, ăn uống, mua sắm, gửi xe, giờ mở cửa, tiện ích, xử lý sự cố (mất đồ, lạc người thân, y tế, thoát hiểm) và cách nhận đồ từ Bé Robi.\n"
            "- Ràng buộc: KHÔNG tiết lộ đơn hàng của người khác, danh sách nhân viên, thông tin vận hành nội bộ hoặc nhận lệnh điều khiển robot."
        )
        return f"{role_rules}\n\n{MALL_FAQ_KNOWLEDGE}"

    elif role == "manager":
        missions = load_json(MISSIONS_FILE, [])
        active_list = [
            f"- Đơn {m.get('id')}: từ {m.get('store')} đến {m.get('destination')} ({m.get('item')})"
            for m in missions if m.get("status") != "COMPLETED"
        ]
        summary = "\n".join(active_list) if active_list else "Hiện chưa có đơn giao hàng nào đang chạy."
        role_rules = (
            "VAI TRÒ NGƯỜI DÙNG: NHÂN VIÊN ĐIỂM PHỤC VỤ / ĐIỀU PHỐI VIÊN.\n"
            "- Quyền hạn: Hỗ trợ thông tin TTTM, quy trình giao nhận giữa Quầy Lễ tân, Shop quần áo, Katinat và KFC, và tóm tắt đơn đang chạy.\n"
            "- Ràng buộc: Không tiết lộ mật khẩu, khóa kết nối hoặc thông tin tài khoản quản trị."
        )
        return f"{role_rules}\n\n{MALL_FAQ_KNOWLEDGE}\n\nĐƠN HÀNG ĐANG THỰC HIỆN:\n{summary}"

    elif role == "admin":
        missions = load_json(MISSIONS_FILE, [])
        active_cnt = sum(1 for m in missions if m.get("status") != "COMPLETED")
        role_rules = (
            "VAI TRÒ NGƯỜI DÙNG: QUẢN TRỊ VIÊN.\n"
            "- Quyền hạn: Hỗ trợ đầy đủ thông tin phục vụ khách hàng và tóm tắt tình hình vận hành chung.\n"
            "- Ràng buộc: Không đọc mật khẩu hay khóa dịch vụ, không dùng thuật ngữ kỹ thuật phức tạp."
        )
        return (
            f"{role_rules}\n\n{MALL_FAQ_KNOWLEDGE}\n\n"
            f"TÌNH HÌNH HIỆN TẠI: Robot đang ở {robot_state.get('current_location', 'Điểm chính')}, "
            f"có {active_cnt} đơn giao hàng đang thực hiện."
        )

    return MALL_FAQ_KNOWLEDGE

def detect_nav_suggestion(user_msg, reply_text=""):
    """Phát hiện câu hỏi có liên quan đến dẫn đường/tìm địa điểm trên bản đồ để gắn nút dẫn đường tương tác."""
    q = (user_msg or "").lower()
    r = (reply_text or "").lower()

    nav_intent_kws = [
        "ở đâu", "đi tới", "đi đến", "dẫn đường", "chỉ đường", "đường đi",
        "muốn tới", "muốn đến", "tới ", "đến ", "tìm ", "vị trí", "chỗ nào",
        "khu nào", "muốn uống", "muốn ăn", "đói", "khát", "cần y tế", "sơ cứu",
        "thất lạc", "mất đồ", "quên đồ", "lạc con", "lạc bé", "lạc người thân",
        "xe đẩy", "xe lăn", "lễ tân", "katinat", "kfc", "quần áo", "thời trang", "shop", "mua đồ", "váy", "áo"
    ]
    if not any(k in q for k in nav_intent_kws):
        return None

    # Ưu tiên khớp trực tiếp địa điểm trong câu hỏi của khách trước
    if any(k in q for k in ["quần áo", "thời trang", "shop quần áo", "mua áo", "mua quần", "váy", "trang phục", "điểm phụ 3"]):
        return {"target": "Điểm phụ 3", "label": "Shop quần áo"}
    if any(k in q for k in ["katinat", "cà phê", "cafe", "trà sữa", "trà trái cây", "uống nước", "đồ uống"]):
        return {"target": "Điểm phụ 1", "label": "Katinat"}
    if any(k in q for k in ["kfc", "gà rán", "burger", "khoai tây", "đồ ăn nhanh", "muốn ăn", "đói"]):
        return {"target": "Điểm phụ 2", "label": "KFC"}
    if any(k in q for k in ["lễ tân", "y tế", "sơ cứu", "thất lạc", "mất đồ", "quên đồ", "lạc con", "lạc bé", "lạc trẻ", "lạc người thân", "xe đẩy", "xe lăn", "chăm sóc khách hàng"]):
        return {"target": "Điểm chính", "label": "Quầy Lễ tân"}

    # Nếu khách chỉ hỏi chung nhưng câu trả lời nhắc cụ thể 1 điểm
    if "shop quần áo" in r and "katinat" not in r and "kfc" not in r:
        return {"target": "Điểm phụ 3", "label": "Shop quần áo"}
    if "katinat" in r and "kfc" not in r and "shop quần áo" not in r:
        return {"target": "Điểm phụ 1", "label": "Katinat"}
    if "kfc" in r and "katinat" not in r and "shop quần áo" not in r:
        return {"target": "Điểm phụ 2", "label": "KFC"}
    if "lễ tân" in r and "katinat" not in r and "kfc" not in r and "shop quần áo" not in r:
        return {"target": "Điểm chính", "label": "Quầy Lễ tân"}
    return None

def call_openrouter_chat(api_key, preferred_model, system_prompt, user_msg, temperature=0.6, max_tokens=800):
    """Gọi OpenRouter API với danh sách model miễn phí (:free), tự động dự phòng khi model bận."""
    candidates = []
    if preferred_model and str(preferred_model).strip():
        candidates.append(str(preferred_model).strip())
    for m in OPENROUTER_FREE_MODELS:
        if m not in candidates:
            candidates.append(m)

    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "http://localhost:8080",
        "X-Title": "Be Robi MegaMall Assistant",
    }

    for model_name in candidates[:3]:
        try:
            payload = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_msg},
                ],
                "temperature": float(temperature),
                "max_tokens": int(max_tokens),
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as res:
                data = json.loads(res.read().decode("utf-8"))
                choices = data.get("choices") or []
                if choices:
                    content = ((choices[0].get("message") or {}).get("content") or "").strip()
                    if content:
                        return content
        except Exception as e:
            print(f"[OpenRouter] Model '{model_name}' tam ban ({e}), thu du phong...")
            continue
    return None

def generate_robi_reply(role, query):
    """Trợ lý nội bộ Bé Robi — dự phòng khi chưa gắn API Key hoặc mất mạng, trả lời tự nhiên bằng tiếng Việt"""
    is_safe, refusal = check_ai_security(query, role)
    if not is_safe:
        return {"reply": refusal, "emotion": "thinking"}

    q = query.lower().strip()

    # Chào hỏi
    if any(k in q for k in ["chào", "hello", "hi", "bạn tên gì", "em tên gì", "bé là ai", "ai đấy"]):
        return {
            "reply": "Dạ em chào anh/chị ạ! Em là Bé Robi — trợ lý hướng dẫn tại TTTM MegaMall. Em có thể chỉ đường đến các gian hàng, quán ăn, nhà vệ sinh, bãi gửi xe hoặc hỗ trợ khi anh/chị gặp sự cố trong trung tâm ạ!",
            "emotion": "waving"
        }

    # Lạc trẻ em / lạc người thân
    if any(k in q for k in ["lạc con", "lạc bé", "lạc trẻ", "lạc người thân", "tìm con", "tìm bé", "thất lạc trẻ"]):
        return {
            "reply": "Dạ anh/chị hãy giữ bình tĩnh nhé! Xin vui lòng đến ngay Quầy Lễ tân hoặc gặp nhân viên bảo vệ gần nhất, cung cấp mô tả trang phục của bé để trung tâm phát thông báo loa toàn khu và hỗ trợ tìm ngay lập tức ạ.",
            "emotion": "thinking"
        }

    # Mất đồ / quên đồ / rơi ví
    if any(k in q for k in ["mất đồ", "quên đồ", "rơi ví", "mất ví", "mất điện thoại", "thất lạc", "bỏ quên", "mất túi"]):
        return {
            "reply": "Dạ anh/chị vui lòng đến Quầy Lễ tân để kiểm tra khu vực giữ đồ thất lạc và để lại thông tin mô tả đồ vật nhé. Nhân viên bảo vệ cũng sẽ hỗ trợ kiểm tra lại khu vực anh/chị vừa đi qua ạ.",
            "emotion": "thinking"
        }

    # Y tế / sơ cứu / mệt / bị thương
    if any(k in q for k in ["y tế", "sơ cứu", "bị thương", "chóng mặt", "ngất", "đau bụng", "bác sĩ", "thuốc", "cấp cứu"]):
        return {
            "reply": "Dạ Phòng Y tế nằm ngay cạnh Quầy Lễ tân ạ. Nếu anh/chị hoặc người đi cùng đang mệt, xin nhờ nhân viên gần nhất gọi hỗ trợ y tế tới ngay vị trí mình đang đứng nhé!",
            "emotion": "thinking"
        }

    # Cháy nổ / thoát hiểm / khẩn cấp
    if any(k in q for k in ["cháy", "khói", "thoát hiểm", "khẩn cấp", "báo động"]):
        return {
            "reply": "Dạ trong tình huống khẩn cấp, anh/chị hãy giữ bình tĩnh, không sử dụng thang máy và di chuyển theo biển chỉ dẫn Lối thoát hiểm màu xanh gần nhất theo hướng dẫn của nhân viên bảo vệ ạ.",
            "emotion": "thinking"
        }

    # Gửi xe / bãi xe
    if any(k in q for k in ["gửi xe", "bãi xe", "đỗ xe", "tầng hầm", "lấy xe", "vé xe"]):
        return {
            "reply": "Dạ bãi giữ xe máy nằm ở tầng hầm B1 và bãi ô tô ở tầng hầm B2 ạ. Quý khách có hóa đơn mua sắm tại MegaMall sẽ được miễn phí 2 giờ gửi xe đầu tiên, anh/chị nhớ đổi mã ưu đãi tại Quầy Lễ tân trước khi xuống hầm nhé!",
            "emotion": "happy"
        }

    # Giờ mở cửa / đóng cửa
    if any(k in q for k in ["mấy giờ", "giờ mở", "giờ đóng", "mở cửa", "đóng cửa", "làm việc"]):
        return {
            "reply": "Dạ TTTM MegaMall mở cửa từ 09:00 sáng đến 22:00 tối tất cả các ngày trong tuần, kể cả cuối tuần và ngày lễ ạ!",
            "emotion": "happy"
        }

    # Wi-Fi / sạc pin / ATM / xe đẩy / xe lăn
    if any(k in q for k in ["wifi", "wi-fi", "mạng", "internet", "sạc", "atm", "rút tiền", "xe đẩy", "xe lăn"]):
        return {
            "reply": "Dạ MegaMall có Wi-Fi miễn phí tên 'MegaMall_FreeWifi' không cần mật khẩu ạ. Cây ATM đặt ngay gần Cửa Chính; còn xe đẩy em bé, xe lăn và sạc dự phòng anh/chị có thể mượn miễn phí tại Quầy Lễ tân nhé!",
            "emotion": "happy"
        }

    # Đổi trả / khiếu nại / hóa đơn
    if any(k in q for k in ["đổi trả", "hoàn tiền", "khiếu nại", "góp ý", "hóa đơn", "bảo hành"]):
        return {
            "reply": "Dạ anh/chị vui lòng giữ hóa đơn mua hàng và liên hệ trực tiếp quầy thu ngân của cửa hàng để được hỗ trợ. Nếu cần giúp đỡ thêm, Quầy Lễ tân luôn sẵn sàng tiếp nhận ạ!",
            "emotion": "talking"
        }

    # Hướng dẫn nhận hàng từ Bé Robi
    if any(k in q for k in ["nhận hàng", "lấy đồ", "giao hàng", "đơn hàng", "bưu phẩm"]):
        if role in ["manager", "admin"]:
            missions = load_json(MISSIONS_FILE, [])
            active_cnt = sum(1 for m in missions if m.get("status") != "COMPLETED")
            return {
                "reply": f"Dạ hiện đang có {active_cnt} đơn giao hàng đang thực hiện. Nhân viên tại điểm lấy chỉ cần đặt bưu phẩm lên khay và bấm xác nhận, sau đó nhân viên tại điểm giao nhận đồ và bấm hoàn tất trên mục Giao hàng ạ!",
                "emotion": "happy"
            }
        return {
            "reply": "Dạ khi Bé Robi giao đồ đến nơi, anh/chị chỉ cần lấy đồ nhẹ nhàng trên khay phía trên của robot và báo nhân viên tại điểm trạm xác nhận hoàn tất nhé ạ!",
            "emotion": "happy"
        }

    # Shop quần áo / thời trang
    if any(k in q for k in ["quần áo", "thời trang", "shop", "mua đồ", "váy", "áo", "trang phục", "điểm phụ 3"]):
        return {
            "reply": "Dạ Shop quần áo nằm ở nhánh phía trên khu vực giữa trung tâm, có nhiều mẫu thời trang và phụ kiện đa dạng ạ. Anh/chị có thể bấm dẫn đường bên dưới để Bé Robi đưa đến tận nơi nhé!",
            "emotion": "laughing"
        }

    # Katinat / cà phê / trà sữa / đồ uống
    if any(k in q for k in ["katinat", "cà phê", "cafe", "trà sữa", "trà", "uống", "nước", "điểm phụ 1"]):
        return {
            "reply": "Dạ quán cà phê Katinat nằm ở khu đồ uống giữa trung tâm với các món cà phê, trà sữa và trà trái cây rất được yêu thích ạ. Anh/chị có thể mở mục Bản đồ để xem vị trí chính xác của Katinat nhé!",
            "emotion": "laughing"
        }

    # KFC / gà rán / đồ ăn nhanh / đói
    if any(k in q for k in ["kfc", "gà rán", "gà", "burger", "đồ ăn nhanh", "ăn", "đói", "khoai tây", "điểm phụ 2"]):
        return {
            "reply": "Dạ cửa hàng gà rán KFC nằm ở khu ẩm thực phía bên trái, phục vụ gà rán, burger và combo gia đình ạ. Ngoài ra nếu anh/chị muốn uống cà phê hay trà thì có Katinat ở khu giữa nhé!",
            "emotion": "laughing"
        }

    # Quầy Lễ tân / nhà vệ sinh / thang máy / tiện ích
    if any(k in q for k in ["lễ tân", "điểm chính", "nhà vệ sinh", "toilet", "wc", "thang máy", "cổng"]):
        return {
            "reply": "Dạ Quầy Lễ tân nằm ngay tại sảnh bên phải, hỗ trợ giải đáp, giữ đồ thất lạc và phòng y tế ạ. Nhà vệ sinh (WC) nằm ngay gần khu hành lang trên cùng tầng, anh/chị xem thêm trong mục Bản đồ nhé!",
            "emotion": "happy"
        }

    # Tình trạng của Robi (chỉ trả lời thân thiện bằng chữ, không đọc thông số kỹ thuật)
    if any(k in q for k in ["khỏe không", "pin", "robot", "mệt không", "đang ở đâu"]):
        loc_map = {"Điểm chính": "Quầy Lễ tân", "Điểm phụ 1": "Katinat", "Điểm phụ 2": "KFC", "Điểm phụ 3": "Shop quần áo"}
        cur_loc = loc_map.get(robot_state.get("current_location", "Điểm chính"), robot_state.get("current_location", "Quầy Lễ tân"))
        return {
            "reply": f"Dạ em Robi đang rất sẵn sàng phục vụ quý khách ạ! Hiện em đang ở khu vực {cur_loc}, anh/chị cần chỉ đường đến Quầy Lễ tân, Shop quần áo, Katinat, KFC hay hỗ trợ gì cứ nhắn em nhé!",
            "emotion": "love"
        }

    # Phản hồi mặc định lịch sự, dẫn dắt về các chủ đề TTTM
    return {
        "reply": "Dạ em Robi chuyên hỗ trợ hướng dẫn tại TTTM MegaMall ạ. Anh/chị có thể hỏi em đường đến Quầy Lễ tân, Shop quần áo, Katinat, KFC, bãi gửi xe, nhà vệ sinh, giờ mở cửa hoặc hỗ trợ khi thất lạc đồ, lạc người thân, cần y tế nhé!",
        "emotion": "talking"
    }


# ========================================================
# HTTP REQUEST HANDLER PHỤC VỤ ĐA TRANG & API
# ========================================================
class RobiServerHandler(SimpleHTTPRequestHandler):

    def end_headers(self):
        # Tắt cache tuyệt đối cho mọi route (/map, /don-hang, /app.js, /style.css...) để điện thoại luôn nhận bản mới nhất
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def address_string(self):
        # Tăng tốc độ phản hồi bằng cách tắt DNS lookup ngược cho localhost
        return self.client_address[0]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=CURRENT_DIR, **kwargs)

    def _send_json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length > 0:
                raw_data = self.rfile.read(content_length).decode("utf-8")
                return json.loads(raw_data)
        except Exception:
            pass
        return {}

    def _get_auth_user(self):
        auth_header = self.headers.get("Authorization", "")
        token = ""
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
        elif hasattr(self, "_current_body") and isinstance(self._current_body, dict) and self._current_body.get("token"):
            token = str(self._current_body.get("token", "")).strip()
        else:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            token = qs.get("token", [""])[0]

        if token and token in active_sessions:
            return active_sessions[token]
        return None

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # ----------------------------------------------------
        # 1. ĐỊNH TUYẾN CÁC TRANG WEB SẠCH (Clean Web Routes)
        # ----------------------------------------------------
        PAGE_ROUTES = [
            "/", "/home", "/trang-chu",
            "/nhan-hang",
            "/map", "/ban-do",
            "/chat", "/tro-chuyen",
            "/don-hang", "/tao-don",
            "/dieu-hanh", "/quan-ly",
            "/logs", "/nhat-ky", "/camera",
            "/cai-dat", "/he-thong"
        ]

        if path in PAGE_ROUTES:
            # Phục vụ index.html cho toàn bộ các route này (SPA Client Router)
            index_file_path = os.path.join(CURRENT_DIR, "index.html")
            try:
                with open(index_file_path, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
            except Exception as e:
                self.send_error(500, f"Lỗi đọc index.html: {e}")
                return

        # ----------------------------------------------------
        # 2. CÁC API DỮ LIỆU
        # ----------------------------------------------------
        if path in ["/api/status", "/api/telemetry", "/api/state"]:
            # Nếu navigator đang chạy vòng lặp 20Hz thì robot_state đã được cập nhật thời gian thực
            if not navigator:
                dl = round(42.0 + (time.time() % 6) * 1.5, 1)
                dr = round(46.0 + (time.time() % 5) * 1.2, 1)
                dist = min(dl, dr)
                robot_state["obstacle_cm"] = dist
                robot_state["ultrasonic_left_cm"] = dl
                robot_state["ultrasonic_right_cm"] = dr
                robot_state["line_sensor"] = {"left": 0, "center": 1, "right": 0}
                robot_state["obstacle_status"] = "Nguy hiểm" if dist < 18 else ("Cảnh báo" if dist < 35 else "An toàn")

            robot_state["oled_i2c"] = f"0x{OLED_I2C_CONFIG['I2C_ADDRESS']:02X} (SDA:GPIO{OLED_I2C_CONFIG['SDA_PIN']}, SCL:GPIO{OLED_I2C_CONFIG['SCL_PIN']})"
            sync_mission_workflow_with_navigator()

            missions = load_json(MISSIONS_FILE, [])
            status_user = self._get_auth_user()
            status_station = str(status_user.get("station", "")).strip() if (status_user and status_user.get("role") != "admin") else ""
            scoped_missions = (
                [m for m in missions if m.get("store") == status_station or m.get("destination") == status_station]
                if status_station else missions
            )
            pending_count = len([m for m in scoped_missions if m.get("status") in ["GOING_TO_PICKUP", "AT_PICKUP", "GOING_TO_DROPOFF", "AT_DROPOFF", "EN_ROUTE", "ARRIVED", "PENDING"]])
            completed_count = len([m for m in scoped_missions if m.get("status") == "COMPLETED"])

            resp_data = dict(robot_state)
            resp_data.update({
                "status": "online",
                "robot": dict(robot_state),
                "active_missions": pending_count,
                "completed_missions": completed_count,
                "total_missions": len(scoped_missions),
                "server_time": datetime.datetime.now().strftime("%H:%M:%S")
            })
            self._send_json(resp_data)
            return

        elif path == "/api/camera/stream":
            qs = urllib.parse.parse_qs(parsed.query)
            cid = (qs.get("cid", [""])[0] or "").strip() or secrets.token_hex(6)
            stop_ev = camera_streamer.register_stream(cid)
            if stop_ev is None:
                self.send_error(503, "Camera CSI/USB chua san sang")
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while not stop_ev.is_set():
                    jpg = camera_streamer.get_jpeg()
                    if jpg:
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                        self.wfile.write(f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii"))
                        self.wfile.write(jpg)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                    stop_ev.wait(0.10)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                camera_streamer.unregister_stream(cid)
            return

        elif path == "/api/map/graph":
            if navigator:
                self._send_json(navigator.get_map_graph())
            else:
                self._send_json({"nodes": {}, "edges": [], "stores": {}})
            return

        elif path == "/api/hardware/pinout":
            self._send_json({
                "board": "Pi4_Robot_Carrier_2Layer (58.5 x 36.85 mm)",
                "area_mm2": 2155.7,
                "layers": ["F.Cu", "B.Cu"],
                "pitch_mm": 2.54,
                "min_clearance_mm": 0.22,
                "trace_width_mm": "0.52 - 1.15",
                "pinout": SCHEMATIC_PINOUT_TABLE
            })
            return

        elif path == "/api/auth/me":
            user = self._get_auth_user()
            if user:
                self._send_json({"authenticated": True, "user": user})
            else:
                self._send_json({"authenticated": False, "role": "guest", "fullName": "Khách Vãng Lai"})
            return

        elif path == "/api/missions":
            sync_mission_workflow_with_navigator()
            user = self._get_auth_user()
            missions = load_json(MISSIONS_FILE, [])

            # Nếu là Khách hàng: KHÔNG trả về số điện thoại và mã OTP của khách khác (Bảo vệ thông tin cá nhân)
            if not user or user.get("role") == "guest":
                sanitized = []
                for m in missions:
                    sanitized.append({
                        "id": m.get("id"),
                        "store": m.get("store"),
                        "destination": m.get("destination"),
                        "status": m.get("status"),
                        "item": m.get("item")
                        # Ẩn customer, phone và otp đối với khách vãng lai
                    })
                self._send_json({"missions": sanitized})
            elif user.get("role") == "admin":
                # Admin được xem toàn bộ đơn hàng của tất cả các cửa hàng
                self._send_json({"missions": missions})
            else:
                # Tài khoản cửa hàng chỉ thấy các đơn liên quan đến mình (điểm gửi hoặc điểm nhận)
                user_station = str(user.get("station", "")).strip()
                if user_station:
                    visible = [
                        m for m in missions
                        if m.get("store") == user_station or m.get("destination") == user_station
                    ]
                else:
                    visible = missions
                self._send_json({"missions": visible})
            return

        elif path in ["/api/users", "/api/admin/users"]:
            user = self._get_auth_user()
            if not user or user.get("role") != "admin":
                self._send_json({"error": "Chỉ Quản trị viên mới được xem danh sách nhân viên."}, 403)
                return
            users = load_json(USERS_FILE, [])
            sanitized = [{k: v for k, v in u.items() if k != "password"} for u in users]
            self._send_json({"users": sanitized})
            return

        elif path == "/api/logs":
            logs = load_json(LOGS_FILE, [])
            self._send_json({"logs": logs})
            return

        elif path == "/api/notifications":
            sync_mission_workflow_with_navigator()
            user = self._get_auth_user()
            if not user:
                self._send_json({"notifications": [], "unread_count": 0})
                return
            user_station = str(user.get("station", "")).strip()
            username = str(user.get("username", ""))
            all_ntfs = load_json(NOTIFICATIONS_FILE, [])
            if user_station:
                visible = [n for n in all_ntfs if n.get("station") == user_station]
            else:
                visible = all_ntfs
            unread = 0
            out = []
            for n in visible[:20]:
                is_read = username in (n.get("readBy") or [])
                if not is_read:
                    unread += 1
                item = dict(n)
                item["read"] = is_read
                out.append(item)
            self._send_json({"notifications": out, "unread_count": unread})
            return

        elif path == "/api/ai/config":
            user = self._get_auth_user()
            config = load_json(AI_CONFIG_FILE, {})
            if not user or user.get("role") != "admin":
                config["apiKey"] = "********" if config.get("apiKey") else ""
            self._send_json(config)
            return

        # Phục vụ file tĩnh thông thường (style.css, app.js, ảnh...)
        super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()
        self._current_body = body

        # 1. Đăng nhập
        if path == "/api/auth/login":
            username = body.get("username", "").strip()
            password = body.get("password", "").strip()

            users = load_json(USERS_FILE, [])
            matched = next((u for u in users if u.get("username") == username and u.get("password") == password), None)

            if matched:
                if not matched.get("isActive", True):
                    self._send_json({"error": "Tài khoản của bạn đang tạm khóa. Vui lòng liên hệ Quản trị viên."}, 403)
                    return
                token = secrets.token_hex(20)
                session = {
                    "id": matched.get("id"),
                    "username": matched.get("username"),
                    "role": matched.get("role"),
                    "station": matched.get("station", ""),
                    "fullName": matched.get("fullName"),
                    "token": token
                }
                active_sessions[token] = session
                save_json(SESSIONS_FILE, active_sessions)
                add_system_log("HỆ THỐNG", f"{matched.get('fullName')} đăng nhập thành công.", "SUCCESS")
                self._send_json({"status": "success", "success": True, "message": f"Chào mừng {matched.get('fullName')}!", "token": token, "user": session})
            else:
                self._send_json({"error": "Tên đăng nhập hoặc mật khẩu không chính xác.", "success": False, "message": "Tên đăng nhập hoặc mật khẩu không đúng."}, 401)
            return

        # 2. Đăng xuất
        elif path == "/api/auth/logout":
            token = body.get("token") or self._get_auth_token_from_header()
            if token in active_sessions:
                del active_sessions[token]
                save_json(SESSIONS_FILE, active_sessions)
            self._send_json({"status": "success", "message": "Đã đăng xuất thành công."})
            return

        # 2b. Tắt luồng Camera khi người dùng chuyển tab hoặc rời trang Điều hành
        elif path == "/api/camera/stop":
            cid = str(body.get("cid", "") or "").strip()
            camera_streamer.stop_client(cid or None)
            self._send_json({"status": "success", "active_clients": camera_streamer.active_client_count()})
            return

        # 3. Trò chuyện Trí tuệ Nhân tạo cùng Bé Robi (Hỗ trợ OpenRouter :free + Ràng buộc TTTM)
        elif path == "/api/ai/chat":
            user_msg = (body.get("message") or body.get("query") or "").strip()
            if not user_msg:
                self._send_json({"error": "Vui lòng nhập câu hỏi của bạn.", "success": False}, 400)
                return

            # Xác định vai trò từ phiên đăng nhập thực tế (không tin role do client tự gửi)
            user = self._get_auth_user()
            role = (user.get("role") if user else "guest") or "guest"

            # Kiểm duyệt bảo mật & phân quyền trước khi gọi AI
            is_safe, refusal = check_ai_security(user_msg, role)
            if not is_safe:
                self._send_json({"status": "refused", "success": True, "reply": refusal, "emotion": "thinking"})
                return

            config = load_json(AI_CONFIG_FILE, {})
            provider = str(config.get("provider", "openrouter") or "openrouter").strip().lower()
            api_key = str(config.get("apiKey", "") or "").strip()
            if provider == "openrouter" and not api_key:
                api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()

            scoped_context = build_scoped_ai_context(role, user_msg)
            system_prompt = (
                "Bạn là Bé Robi, trợ lý hướng dẫn thân thiện tại Trung tâm thương mại MegaMall (chỉ có ĐÚNG 1 TẦNG DUY NHẤT theo bản đồ).\n"
                "QUY TẮC BẮT BUỘC:\n"
                "1. Luôn trả lời bằng tiếng Việt tự nhiên, lịch sự, xưng 'em' và gọi người hỏi là 'anh/chị' hoặc 'quý khách'.\n"
                "2. Trả lời ngắn gọn, rõ ràng, dễ hiểu trong 2 đến 3 câu.\n"
                "3. TUYỆT ĐỐI không nhắc đến thông số kỹ thuật của robot hay hệ thống (không nói về pin, điện áp, cảm biến, cm, GPIO, mã lỗi, API, tên mô hình AI).\n"
                "4. CHỈ sử dụng đúng 4 địa điểm có trên bản đồ 1 tầng là Quầy Lễ tân, Shop quần áo, Katinat và KFC; KHÔNG tự bịa thêm tầng 2/3/4/5, rạp phim hay cửa hàng khác.\n"
                "5. CHỈ trả lời các nội dung liên quan đến trung tâm thương mại MegaMall (chỉ đường, Quầy Lễ tân, Shop quần áo, Katinat, KFC, gửi xe, tiện ích, giờ mở cửa, sự cố khách hàng như mất đồ, lạc trẻ em, y tế, thoát hiểm, giao nhận đồ). Nếu câu hỏi ngoài phạm vi hoặc yêu cầu nhạy cảm, hãy từ chối khéo léo.\n"
                "6. Tuân thủ nghiêm ngặt phạm vi quyền hạn theo vai trò dưới đây.\n\n"
                f"{scoped_context}"
            )

            # Gọi OpenRouter API với model miễn phí (:free)
            if api_key and provider == "openrouter":
                ans = call_openrouter_chat(
                    api_key=api_key,
                    preferred_model=config.get("model", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"),
                    system_prompt=system_prompt,
                    user_msg=user_msg,
                    temperature=config.get("temperature", 0.6),
                    max_tokens=config.get("maxTokens", 800),
                )
                if ans:
                    robot_state["emotion"] = "happy"
                    nav_action = detect_nav_suggestion(user_msg, ans)
                    speak_on_pi(ans)
                    self._send_json({"status": "success", "success": True, "reply": ans, "emotion": "happy", "navAction": nav_action})
                    return

            # Hỗ trợ tương thích nếu Admin chọn Gemini
            elif api_key and provider == "gemini":
                try:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{config.get('model', 'gemini-2.0-flash')}:generateContent?key={api_key}"
                    payload = {"contents": [{"parts": [{"text": f"{system_prompt}\n\nCÂU HỎI CỦA KHÁCH: {user_msg}\n\nBÉ ROBI TRẢ LỜI:"}]}]}
                    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                    with urllib.request.urlopen(req, timeout=10) as res:
                        data = json.loads(res.read().decode("utf-8"))
                        ans = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                        if ans:
                            robot_state["emotion"] = "happy"
                            nav_action = detect_nav_suggestion(user_msg, ans)
                            speak_on_pi(ans)
                            self._send_json({"status": "success", "success": True, "reply": ans, "emotion": "happy", "navAction": nav_action})
                            return
                except Exception as e:
                    print(f"[AI] Goi Gemini tam gian doan ({e}), chuyen sang tro ly noi bo.")

            # Trợ lý nội bộ Bé Robi (luôn hoạt động mượt mà ngay cả khi chưa nhập API Key hoặc mất mạng)
            res = generate_robi_reply(role, user_msg)
            robot_state["emotion"] = res.get("emotion", "happy")
            nav_action = detect_nav_suggestion(user_msg, res["reply"])
            speak_on_pi(res["reply"])
            self._send_json({"status": "success", "success": True, "reply": res["reply"], "emotion": res["emotion"], "navAction": nav_action})
            return

        # 4A. Xác nhận đã đặt hàng lên nóc robot -> Chỉ cho phép khi robot ĐÃ ĐẾN điểm lấy (AT_PICKUP)
        elif path == "/api/missions/loaded":
            user = self._get_auth_user()
            if not user or user.get("role") not in ["admin", "manager"]:
                self._send_json({"error": "Chỉ nhân viên điểm trạm hoặc Quản trị viên mới có quyền xác nhận đặt hàng."}, 403)
                return

            sync_mission_workflow_with_navigator()
            mission_id = str(body.get("missionId", "")).strip()
            missions = load_json(MISSIONS_FILE, [])
            matched = next((m for m in missions if m.get("id") == mission_id), None)
            if not matched:
                self._send_json({"error": "Không tìm thấy đơn hàng cần xác nhận."}, 404)
                return
            user_station = str(user.get("station", "")).strip()
            if user_station and user_station != matched.get("store"):
                self._send_json({"error": f"Chỉ tài khoản {matched.get('store')} mới được bấm xác nhận đã đặt bưu phẩm cho đơn này."}, 403)
                return
            if matched.get("status") == "GOING_TO_PICKUP":
                self._send_json({"error": f"Bé Robi vẫn đang trên đường đến {matched.get('store')}. Vui lòng đợi robot đến nơi rồi mới đặt hàng."}, 400)
                return
            if matched.get("status") != "AT_PICKUP":
                self._send_json({"error": "Đơn hàng này không ở trạng thái chờ đặt hàng lên nóc."}, 400)
                return

            matched["status"] = "GOING_TO_DROPOFF"
            matched["loadedAt"] = datetime.datetime.now().strftime("%H:%M:%S")
            save_json(MISSIONS_FILE, missions)

            dest_store = matched.get("destination", "Điểm phụ 1")
            robot_state["nav_state"] = "FOLLOW_LINE"
            robot_state["target_store"] = dest_store
            nav_path = []
            if navigator:
                nav_res = navigator.start_navigation(dest_store, patrol=False)
                nav_path = nav_res.get("path", [])

            robot_state["emotion"] = "happy"
            speak_on_pi(f"Đã nhận bưu phẩm. Bé Robi bắt đầu giao hàng đến {_station_voice_name(dest_store)}.")
            add_system_log("GIAO HÀNG", f"Nhân viên đã để bưu phẩm đơn #{matched['id']} và xác nhận. Robot bắt đầu chạy tới '{dest_store}'.", "INFO")
            add_station_notification(
                dest_store,
                matched["id"],
                f"Robot đang giao đơn {matched['id']} đến bạn",
                f"Nhân viên {matched.get('store')} đã đặt '{matched.get('item')}' lên robot. Robot đang di chuyển đến {dest_store}.",
                "info",
            )
            self._send_json({
                "status": "success",
                "success": True,
                "message": f"Đã xác nhận để bưu phẩm! Bé Robi đang di chuyển đến {dest_store}.",
                "mission": matched,
                "path": nav_path
            })
            return

        # 4B. Nhân viên điểm nhận xác nhận đã lấy đồ -> Chỉ cho phép khi robot ĐÃ ĐẾN điểm giao (AT_DROPOFF)
        elif path in ["/api/missions/complete", "/api/missions/confirm", "/api/missions/unlock"]:
            user = self._get_auth_user()
            sync_mission_workflow_with_navigator()
            mission_id = str(body.get("missionId", "")).strip()
            missions = load_json(MISSIONS_FILE, [])

            matched = next((m for m in missions if m.get("id") == mission_id), None) if mission_id else next((m for m in missions if m.get("status") == "AT_DROPOFF"), None)

            if not matched:
                self._send_json({"error": "Hiện không có đơn hàng nào đang chờ hoàn tất trên robot.", "success": False}, 404)
                return

            user_station = str(user.get("station", "")).strip() if user else ""
            if user_station and user_station != matched.get("destination"):
                self._send_json({"error": f"Chỉ tài khoản {matched.get('destination')} mới được xác nhận đã nhận bưu phẩm cho đơn này.", "success": False}, 403)
                return

            if matched.get("status") != "AT_DROPOFF":
                self._send_json({"error": f"Bé Robi vẫn đang di chuyển tới {matched.get('destination')}. Vui lòng đợi robot đến nơi rồi mới xác nhận kết thúc đơn.", "success": False}, 400)
                return

            matched["status"] = "COMPLETED"
            matched["completedAt"] = datetime.datetime.now().strftime("%H:%M - %d/%m/%Y")
            save_json(MISSIONS_FILE, missions)

            return_path = []
            if navigator:
                nav_res = navigator.start_navigation("Điểm chính", patrol=False, face_home_after=True)
                return_path = nav_res.get("path", [])

            robot_state["emotion"] = "laughing"
            speak_on_pi("Đã giao hàng thành công. Bé Robi xin phép quay về Quầy Lễ tân ạ.")
            add_system_log("GIAO HÀNG", f"Đã nhận bưu phẩm đơn #{matched.get('id')} tại '{matched.get('destination')}'. Robot tự động quay đầu về lại Điểm chính.", "SUCCESS")
            add_station_notification(
                matched.get("store", ""),
                matched.get("id", ""),
                f"Đơn {matched.get('id')} đã giao thành công!",
                f"Nhân viên {matched.get('destination')} đã xác nhận nhận '{matched.get('item')}'. Robot đang tự động quay về Điểm chính.",
                "success",
            )

            self._send_json({
                "status": "success",
                "success": True,
                "message": f"Đã giao xong đơn #{matched.get('id')}! Bé Robi đang tự động quay lại Điểm chính.",
                "store": matched.get("store"),
                "destination": matched.get("destination"),
                "item": matched.get("item"),
                "path": return_path
            })
            return

        elif path == "/api/notifications/read":
            user = self._get_auth_user()
            if not user:
                self._send_json({"status": "ok"})
                return
            username = str(user.get("username", ""))
            user_station = str(user.get("station", "")).strip()
            all_ntfs = load_json(NOTIFICATIONS_FILE, [])
            for n in all_ntfs:
                if not user_station or n.get("station") == user_station:
                    rb = n.get("readBy") or []
                    if username not in rb:
                        rb.append(username)
                        n["readBy"] = rb
            save_json(NOTIFICATIONS_FILE, all_ntfs)
            self._send_json({"status": "ok", "unread_count": 0})
            return

        # 5. Tạo đơn giao hàng nội bộ giữa các cửa hàng -> Robot tự động chạy tới cửa hàng lấy hàng
        elif path in ["/api/missions/create", "/api/missions"]:
            user = self._get_auth_user()
            if not user or user.get("role") not in ["admin", "manager"]:
                self._send_json({"error": "Chỉ Điều phối viên hoặc Quản trị viên mới có quyền tạo đơn giao hàng."}, 403)
                return

            store = body.get("store", "").strip()
            destination = body.get("destination", "").strip()
            receiver = (body.get("receiver") or body.get("customer") or "").strip()
            item = body.get("item", "").strip()

            if not store or not destination or not item:
                self._send_json({"error": "Vui lòng chọn cửa hàng lấy, cửa hàng nhận và nhập nội dung hàng hóa."}, 400)
                return

            if store.lower() == destination.lower():
                self._send_json({"error": "Cửa hàng lấy hàng và cửa hàng nhận hàng không được trùng nhau."}, 400)
                return

            if user.get("role") != "admin":
                user_station = str(user.get("station", "")).strip()
                if user_station and user_station not in (store, destination):
                    self._send_json({"error": f"Tài khoản {user_station} chỉ được tạo đơn có điểm lấy hoặc điểm giao là cửa hàng của mình."}, 403)
                    return

            missions = load_json(MISSIONS_FILE, [])
            new_m = {
                "id": f"ĐƠN-{len(missions)+1:03d}",
                "store": store,
                "destination": destination,
                "customer": receiver or f"Nhân viên {destination}",
                "item": item,
                "status": "GOING_TO_PICKUP",
                "createdAt": datetime.datetime.now().strftime("%H:%M - %d/%m/%Y")
            }
            missions.insert(0, new_m)
            save_json(MISSIONS_FILE, missions)

            robot_state["nav_state"] = "FOLLOW_LINE"
            robot_state["target_store"] = store
            nav_path = []
            if navigator:
                nav_res = navigator.start_navigation(store, patrol=False)
                nav_path = nav_res.get("path", [])
            sync_mission_workflow_with_navigator()
            # Đọc lại trạng thái mới nhất (nếu robot đang đứng sẵn ở điểm lấy sẽ chuyển ngay AT_PICKUP)
            missions_latest = load_json(MISSIONS_FILE, [])
            cur_m = next((m for m in missions_latest if m.get("id") == new_m["id"]), new_m)

            add_system_log("GIAO HÀNG", f"Tạo đơn #{new_m['id']}: {store} → {destination} ({item}).", "INFO")
            if cur_m.get("status") != "AT_PICKUP":
                speak_on_pi(f"Có đơn hàng mới. Bé Robi bắt đầu di chuyển đến {_station_voice_name(store)} để lấy hàng giao sang {_station_voice_name(destination)}.")
                add_station_notification(
                    store,
                    new_m["id"],
                    f"Đơn mới {new_m['id']}: Robot đang đến {store}",
                    f"Chuẩn bị bưu phẩm '{item}' để gửi sang {destination}.",
                    "info",
                )
            add_station_notification(
                destination,
                new_m["id"],
                f"Sắp có đơn {new_m['id']} từ {store}",
                f"Bưu phẩm '{item}' chuẩn bị được robot giao đến {destination}.",
                "info",
            )

            msg_txt = (
                f"Robot đang ở sẵn {store}! Vui lòng đặt bưu phẩm lên robot và bấm xác nhận đi giao."
                if cur_m.get("status") == "AT_PICKUP"
                else f"Đã tạo đơn #{new_m['id']}! Robot đang đi đến {store} để lấy hàng."
            )
            self._send_json({
                "status": "success",
                "success": True,
                "message": msg_txt,
                "mission": cur_m,
                "path": nav_path
            })
            return

        # 6. Điều khiển di chuyển Robot
        elif path in ["/api/control", "/api/motor/control"]:
            user = self._get_auth_user()
            action = body.get("action", "stop").lower()

            # Điều hướng tự hành thời gian thực tới điểm đích (bám line + né vật cản + nhận diện góc cua)
            if action == "navigate_to":
                if not user or user.get("role") not in ["admin", "manager"]:
                    self._send_json({"error": "Chỉ Quản lý hoặc Quản trị viên mới có quyền điều hướng robot."}, 403)
                    return
                target = body.get("target", "Điểm chính")
                if navigator:
                    res = navigator.start_navigation(target, patrol=False)
                    if res.get("success", True):
                        name = _station_voice_name(target)
                        if "đang ở ngay" in str(res.get("message", "")).lower():
                            speak_on_pi(f"Bé Robi đang ở ngay {name} rồi ạ.")
                        else:
                            speak_on_pi(f"Bé Robi bắt đầu dẫn đường đến {name}.")
                    self._send_json({
                        "status": "ok",
                        "success": True,
                        "target": target,
                        "path": res.get("path", []),
                        "map_x": robot_state["map_x"],
                        "map_y": robot_state["map_y"],
                        "heading": robot_state["heading"],
                        "location": robot_state["current_location"]
                    })
                    return

            # Điều khiển thủ công trên trang Điều hành: chỉ cho phép Admin
            if not user or user.get("role") != "admin":
                self._send_json({"error": "Chỉ Quản trị viên (Admin) mới có quyền điều khiển di chuyển thủ công robot."}, 403)
                return

            speed = int(body.get("speed", robot_state["speed"]))
            speed = max(20, min(100, speed))
            robot_state["speed"] = speed

            dir_map = {
                "forward": "Đang tiến",
                "backward": "Đang lùi",
                "reverse": "Đang lùi",
                "turn_left": "Đang xoay trái",
                "turn_right": "Đang xoay phải",
                "spin_left": "Đang xoay trái",
                "spin_right": "Đang xoay phải",
                "strafe_left": "Đang xoay trái",
                "strafe_right": "Đang xoay phải",
                "stop": "Đứng yên",
                "brake": "Đã phanh"
            }
            robot_state["direction"] = dir_map.get(action, "Đang di chuyển")

            # Cập nhật vị trí và góc quay hướng trên bản đồ 2D siêu thị
            step = (speed / 100.0) * 18.0
            heading = robot_state.get("heading", 0.0)
            map_x = robot_state.get("map_x", 480.0)
            map_y = robot_state.get("map_y", 280.0)

            if action in ["turn_left", "spin_left", "strafe_left"]:
                heading = (heading - 25.0) % 360.0
            elif action in ["turn_right", "spin_right", "strafe_right"]:
                heading = (heading + 25.0) % 360.0
            elif action == "forward":
                rad = math.radians(heading)
                map_x += math.sin(rad) * step
                map_y -= math.cos(rad) * step
            elif action in ["backward", "reverse"]:
                rad = math.radians(heading)
                map_x -= math.sin(rad) * (step * 0.7)
                map_y += math.cos(rad) * (step * 0.7)
            elif action == "strafe_left":
                rad = math.radians(heading)
                map_x -= math.cos(rad) * (step * 0.7)
                map_y -= math.sin(rad) * (step * 0.7)
            elif action == "strafe_right":
                rad = math.radians(heading)
                map_x += math.cos(rad) * (step * 0.7)
                map_y += math.sin(rad) * (step * 0.7)

            # Giới hạn trong khuôn viên siêu thị (60 <= x <= 1140, 60 <= y <= 780)
            map_x = max(60.0, min(1140.0, map_x))
            map_y = max(60.0, min(780.0, map_y))

            robot_state["heading"] = round(heading, 1)
            robot_state["map_x"] = round(map_x, 1)
            robot_state["map_y"] = round(map_y, 1)
            if navigator:
                navigator.sync_manual_pose(map_x, map_y, heading)

            # Cập nhật nhãn vị trí hiển thị theo bản đồ 1 điểm chính + 3 điểm phụ
            if map_x > 800:
                robot_state["current_location"] = "Điểm chính"
            elif map_y < 260:
                robot_state["current_location"] = "Điểm phụ 3"
            elif map_x < 380 and map_y > 540:
                robot_state["current_location"] = "Điểm phụ 2"
            elif map_x < 380:
                robot_state["current_location"] = "Góc cua trái"
            elif map_y > 540:
                robot_state["current_location"] = "Điểm phụ 1"
            else:
                robot_state["current_location"] = "Ngã tư giữa"

            if action != "stop" and (time.time() - robot_state.get("last_log_drive", 0) > 4):
                robot_state["last_log_drive"] = time.time()
                add_system_log("ĐIỀU HƯỚNG", f"{robot_state['direction']} ({speed}%).", "INFO")

            if robot_hw:
                if action == "forward": robot_hw.forward(speed)
                elif action in ["backward", "reverse"]: robot_hw.reverse(speed)
                elif action == "turn_left": robot_hw.turn_left(speed)
                elif action == "turn_right": robot_hw.turn_right(speed)
                elif action == "spin_left": robot_hw.spin_left(speed)
                elif action == "spin_right": robot_hw.spin_right(speed)
                elif action == "strafe_left": robot_hw.strafe_left(speed)
                elif action == "strafe_right": robot_hw.strafe_right(speed)
                elif action == "stop": robot_hw.stop()
                elif action == "brake": robot_hw.brake()

            self._send_json({
                "status": "ok",
                "success": True,
                "direction": robot_state["direction"],
                "speed": speed,
                "map_x": robot_state["map_x"],
                "map_y": robot_state["map_y"],
                "heading": robot_state["heading"],
                "location": robot_state["current_location"]
            })
            return

        # 6B. Điều hướng tự hành thời gian thực (Khách hàng được nhờ dẫn đường tới cửa hàng; Tuần tra chỉ dành cho Quản lý)
        elif path == "/api/nav/start":
            user = self._get_auth_user()
            is_staff = bool(user and user.get("role") in ["admin", "manager"])
            if body.get("patrol") and not is_staff:
                self._send_json({"error": "Chỉ Điều phối viên hoặc Quản trị viên mới có quyền bật chế độ tuần tra."}, 403)
                return
            if not navigator:
                self._send_json({"error": "Bộ điều hướng tự hành chưa sẵn sàng."}, 500)
                return

            # Nếu là khách nhờ dẫn đường trong lúc robot đang bận giao hàng (kể cả lúc đang chờ đặt/nhận hàng)
            if not is_staff:
                missions = load_json(MISSIONS_FILE, [])
                busy = any(m.get("status") != "COMPLETED" for m in missions)
                if busy:
                    self._send_json({"error": "Bé Robi hiện đang bận giao đơn hàng. Quý khách vui lòng đợi trong giây lát nhé!"}, 409)
                    return

            if body.get("patrol"):
                res = navigator.start_patrol()
                if res.get("success", True):
                    speak_on_pi("Bé Robi bắt đầu tuần tra các điểm trạm.")
            else:
                target = body.get("target", "Điểm chính")
                robot_state["nav_state"] = "FOLLOW_LINE"
                robot_state["target_store"] = target
                res = navigator.start_navigation(target, patrol=False)
                if res.get("success", True):
                    name = _station_voice_name(target)
                    if "đang ở ngay" in str(res.get("message", "")).lower():
                        speak_on_pi(f"Bé Robi đang ở ngay {name} rồi ạ.")
                    else:
                        speak_on_pi(f"Bé Robi bắt đầu dẫn đường đến {name}. Xin mời anh chị đi theo em nhé.")
                if not is_staff:
                    add_system_log("DẪN ĐƯỜNG", f"Khách hàng nhờ Bé Robi dẫn đường đến {target}.", "INFO")
            self._send_json(res)
            return

        elif path == "/api/nav/set_position":
            user = self._get_auth_user()
            if not user or user.get("role") not in ["admin", "manager", "staff"]:
                self._send_json({"error": "Chỉ Nhân viên, Quản lý hoặc Quản trị viên mới có quyền đặt vị trí ban đầu của robot."}, 403)
                return
            station = str(body.get("station", "")).strip()
            if not station:
                self._send_json({"error": "Vui lòng chọn điểm vị trí ban đầu (Điểm chính, Điểm phụ 1, Điểm phụ 2 hoặc Điểm phụ 3)."}, 400)
                return
            if navigator:
                res = navigator.set_initial_station(station)
                if not res.get("success"):
                    self._send_json({"error": res.get("error", "Không thể đặt vị trí.")}, 400)
                    return
                self._send_json(res)
                return
            self._send_json({"error": "Bộ điều hướng chưa sẵn sàng."}, 500)
            return

        elif path == "/api/nav/stop":
            user = self._get_auth_user()
            if not user or user.get("role") not in ["admin", "manager"]:
                self._send_json({"error": "Chỉ Quản lý mới có quyền dừng chế độ tự hành."}, 403)
                return
            if navigator:
                navigator.stop_navigation(emergency=False)
            self._send_json({"status": "ok", "success": True, "message": "Đã dừng chế độ tự hành bám line."})
            return

        elif path == "/api/nav/obstacle":
            user = self._get_auth_user()
            if not user or user.get("role") not in ["admin", "manager"]:
                self._send_json({"error": "Chỉ Quản lý mới có quyền quản lý vật cản thử nghiệm."}, 403)
                return
            if not navigator:
                self._send_json({"error": "Bộ điều hướng chưa sẵn sàng."}, 500)
                return
            if body.get("action") == "clear":
                navigator.clear_obstacles()
                self._send_json({"status": "ok", "success": True, "obstacles": []})
            else:
                obs = navigator.add_obstacle(body.get("x"), body.get("y"), body.get("r", 15.0))
                self._send_json({"status": "ok", "success": True, "obstacle": obs, "obstacles": list(navigator.obstacles)})
            return

        # 7. Dừng khẩn cấp
        elif path == "/api/motor/emergency":
            if navigator:
                navigator.stop_navigation(emergency=True)
            else:
                robot_state["direction"] = "DỪNG KHẨN CẤP"
                robot_state["status_text"] = "Đã dừng khẩn cấp"
                if robot_hw:
                    robot_hw.brake()
                    robot_hw.disable()
            add_system_log("ĐIỀU HƯỚNG", "Kích hoạt lệnh DỪNG KHẨN CẤP (Phanh cứng & ngắt động cơ).", "WARNING")
            self._send_json({"status": "ok", "success": True, "message": "Đã phanh cứng và dừng robot khẩn cấp!"})
            return

        # 8. Quản lý tài khoản (Admin)
        elif path in ["/api/users/create", "/api/admin/users/create"]:
            user = self._get_auth_user()
            if not user or user.get("role") != "admin":
                self._send_json({"error": "Chỉ Quản trị viên mới có quyền tạo tài khoản."}, 403)
                return

            username = body.get("username", "").strip()
            password = body.get("password", "").strip()
            fullName = (body.get("fullName") or body.get("full_name") or "").strip()
            if not username or not password or not fullName:
                self._send_json({"error": "Vui lòng điền đủ thông tin."}, 400)
                return

            users = load_json(USERS_FILE, [])
            if any(u.get("username") == username for u in users):
                self._send_json({"error": "Tên đăng nhập đã tồn tại."}, 400)
                return

            new_u = {
                "id": f"usr_{secrets.token_hex(3)}",
                "username": username,
                "password": password,
                "role": body.get("role", "manager"),
                "fullName": fullName,
                "phone": body.get("phone", ""),
                "isActive": True,
                "createdAt": datetime.datetime.now().strftime("%d/%m/%Y")
            }
            users.append(new_u)
            save_json(USERS_FILE, users)
            self._send_json({"status": "success", "message": "Đã thêm nhân viên thành công!"})
            return

        # 9. Bật/Khóa tài khoản
        elif path == "/api/users/toggle":
            user = self._get_auth_user()
            if not user or user.get("role") != "admin":
                self._send_json({"error": "Chỉ Quản trị viên mới có quyền."}, 403)
                return

            uid = body.get("userId")
            users = load_json(USERS_FILE, [])
            for u in users:
                if u.get("id") == uid:
                    if u.get("role") == "admin":
                        self._send_json({"error": "Không thể khóa Admin gốc."}, 400)
                        return
                    u["isActive"] = not u.get("isActive", True)
                    save_json(USERS_FILE, users)
                    self._send_json({"status": "success", "isActive": u["isActive"]})
                    return
            self._send_json({"error": "Không tìm thấy tài khoản."}, 404)
            return

        # 10. Lưu cấu hình AI (Admin)
        elif path == "/api/ai/config":
            user = self._get_auth_user()
            if not user or user.get("role") != "admin":
                self._send_json({"error": "Chỉ Admin mới có quyền cấu hình AI."}, 403)
                return

            config = load_json(AI_CONFIG_FILE, {})
            if "provider" in body: config["provider"] = body["provider"]
            if "model" in body: config["model"] = body["model"]
            if "apiKey" in body and body["apiKey"] != "********":
                config["apiKey"] = body["apiKey"]
            save_json(AI_CONFIG_FILE, config)
            self._send_json({"status": "success", "message": "Đã lưu thiết lập AI vào api_config.json thành công!"})
            return

        # 10b. Kiểm tra kết nối API AI (Test API - Admin)
        elif path == "/api/ai/test":
            user = self._get_auth_user()
            if not user or user.get("role") != "admin":
                self._send_json({"error": "Chỉ Admin mới có quyền kiểm tra API."}, 403)
                return

            config = load_json(AI_CONFIG_FILE, {})
            provider = str(body.get("provider") or config.get("provider", "openrouter")).strip().lower()
            model = str(body.get("model") or config.get("model", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free")).strip()
            req_key = str(body.get("apiKey") or "").strip()
            api_key = config.get("apiKey", "").strip() if (not req_key or req_key == "********") else req_key
            if provider == "openrouter" and not api_key:
                api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()

            t0 = time.monotonic()
            if provider == "local":
                res_local = generate_robi_reply("Shop quần áo ở đâu?", role="admin")
                ms = int((time.monotonic() - t0) * 1000)
                self._send_json({
                    "status": "success",
                    "ok": True,
                    "provider": "local",
                    "model": "offline-robi",
                    "latency_ms": ms,
                    "reply": res_local.get("reply", ""),
                    "message": f"Chế độ Nội bộ (Offline) hoạt động ổn định ({ms} ms)."
                })
                return

            if provider == "openrouter":
                if not api_key:
                    self._send_json({
                        "status": "error",
                        "ok": False,
                        "error": "Chưa nhập OpenRouter API Key (vui lòng nhập vào form hoặc file code/website/api_config.json)."
                    }, 400)
                    return
                try:
                    url = "https://openrouter.ai/api/v1/chat/completions"
                    headers = {
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {api_key}",
                        "HTTP-Referer": "http://localhost:8080",
                        "X-Title": "Be Robi API Test",
                    }
                    payload = {
                        "model": model,
                        "messages": [
                            {"role": "system", "content": "Trả lời ngắn gọn 1 câu bằng tiếng Việt để xác nhận kết nối thành công."},
                            {"role": "user", "content": "Xin chào Bé Robi, hãy xác nhận kết nối API."}
                        ],
                        "temperature": 0.3,
                        "max_tokens": 400,
                    }
                    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
                    with urllib.request.urlopen(req, timeout=20) as resp:
                        raw = json.loads(resp.read().decode("utf-8"))
                    ms = int((time.monotonic() - t0) * 1000)
                    choices = raw.get("choices") or []
                    reply_txt = ""
                    if choices:
                        reply_txt = str(choices[0].get("message", {}).get("content", "")).strip()
                    used_model = raw.get("model") or model
                    self._send_json({
                        "status": "success",
                        "ok": True,
                        "provider": "openrouter",
                        "model": used_model,
                        "latency_ms": ms,
                        "reply": reply_txt or "Kết nối OpenRouter thành công!",
                        "message": f"Kết nối OpenRouter thành công ({ms} ms) • Model: {used_model}"
                    })
                    return
                except urllib.error.HTTPError as e:
                    ms = int((time.monotonic() - t0) * 1000)
                    err_body = ""
                    try:
                        err_body = e.read().decode("utf-8", errors="ignore")[:220]
                    except Exception:
                        pass
                    self._send_json({
                        "status": "error",
                        "ok": False,
                        "latency_ms": ms,
                        "error": f"Lỗi HTTP {e.code} từ OpenRouter ({ms} ms): {err_body or e.reason}"
                    }, 400)
                    return
                except Exception as e:
                    ms = int((time.monotonic() - t0) * 1000)
                    self._send_json({
                        "status": "error",
                        "ok": False,
                        "latency_ms": ms,
                        "error": f"Không thể kết nối OpenRouter ({ms} ms): {e}"
                    }, 500)
                    return

            self._send_json({
                "status": "error",
                "ok": False,
                "error": f"Provider '{provider}' chưa hỗ trợ test trực tiếp."
            }, 400)
            return

        self._send_json({"error": "Không tìm thấy yêu cầu."}, 404)

    def _get_auth_token_from_header(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        return ""


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


oled_manager = None


def get_oled_status_snapshot():
    """Trả về trạng thái đơn đang giao & tự hành cho màn hình OLED (ẩn QR khi đang bận)."""
    missions = load_json(MISSIONS_FILE, [])
    active_mission = next((m for m in missions if m.get("status") != "COMPLETED"), None)
    return {
        "active_mission": active_mission,
        "nav_state": robot_state.get("nav_state", "IDLE"),
        "target_store": robot_state.get("target_store") or "",
        "current_location": robot_state.get("current_location") or "Điểm chính",
    }


def shutdown_all():
    """Dừng toàn bộ bộ điều hướng, camera, OLED, phanh & ngắt động cơ, giải phóng GPIO khi bấm Ctrl+C."""
    if oled_manager is not None:
        try:
            oled_manager.stop()
        except Exception:
            pass
    try:
        camera_streamer.stop()
    except Exception:
        pass
    if navigator:
        try:
            navigator._stop_event.set()
            navigator.stop_navigation(emergency=True)
        except Exception:
            pass
    if robot_hw:
        for fn in ("brake", "stop", "disable", "cleanup"):
            try:
                method = getattr(robot_hw, fn, None)
                if callable(method):
                    method()
            except Exception:
                pass
    for dev in (sonar_hw, line_hw):
        if dev is not None:
            for fn in ("cleanup", "close"):
                try:
                    method = getattr(dev, fn, None)
                    if callable(method):
                        method()
                except Exception:
                    pass


def _get_lan_ip():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _ensure_self_signed_cert(lan_ip):
    """Tạo chứng chỉ TLS tự ký (lưu ở /tmp/robi_ssl) để mở HTTPS :8443 cho Micro trên PC & điện thoại."""
    ssl_dir = os.path.join(tempfile.gettempdir(), "robi_ssl")
    os.makedirs(ssl_dir, exist_ok=True)
    cert_file = os.path.join(ssl_dir, f"cert_{lan_ip.replace('.', '_')}.pem")
    key_file = os.path.join(ssl_dir, f"key_{lan_ip.replace('.', '_')}.pem")
    if os.path.exists(cert_file) and os.path.exists(key_file):
        return cert_file, key_file

    openssl_bin = shutil.which("openssl")
    if not openssl_bin:
        return None, None
    san = f"DNS:localhost,IP:127.0.0.1,IP:{lan_ip}" if lan_ip != "127.0.0.1" else "DNS:localhost,IP:127.0.0.1"
    try:
        res = subprocess.run(
            [
                openssl_bin, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", key_file, "-out", cert_file,
                "-days", "365", "-subj", "/CN=BeRobi",
                "-addext", f"subjectAltName={san}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        if res.returncode == 0 and os.path.exists(cert_file) and os.path.exists(key_file):
            return cert_file, key_file
    except Exception as e:
        print(f"[HTTPS] Không tạo được chứng chỉ tự ký: {e}")
    return None, None


def run_server(port=8080):
    global oled_manager
    if OledDisplayManager is not None:
        oled_manager = OledDisplayManager(
            port=port,
            i2c_bus=OLED_I2C_CONFIG.get("I2C_BUS", 1),
            i2c_addr=OLED_I2C_CONFIG.get("I2C_ADDRESS", 0x3C),
            state_provider=get_oled_status_snapshot,
        )
        oled_manager.start()

    lan_ip = _get_lan_ip()
    https_port = int(os.environ.get("ROBI_HTTPS_PORT", "8443"))
    httpd = ThreadedHTTPServer(("", port), RobiServerHandler)

    https_httpd = None
    cert_file, key_file = _ensure_self_signed_cert(lan_ip)
    if cert_file and key_file:
        try:
            import ssl
            https_httpd = ThreadedHTTPServer(("", https_port), RobiServerHandler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
            https_httpd.socket = ctx.wrap_socket(https_httpd.socket, server_side=True)
            threading.Thread(target=https_httpd.serve_forever, daemon=True).start()
        except Exception as e:
            print(f"[HTTPS] Chưa bật được HTTPS :{https_port}: {e}")
            https_httpd = None

    print("=" * 65)
    print("✨ MÁY CHỦ BÉ ROBI - ROBOT PHỤC VỤ THÔNG MINH MEGAMALL")
    print(f"🌐 HTTP  : http://{lan_ip}:{port}  (localhost:{port})")
    if https_httpd is not None:
        print(f"🔒 HTTPS : https://{lan_ip}:{https_port}/chat  (Hỗ trợ Micro trên PC & điện thoại)")
    print(f"📱 Các đường dẫn: /home, /nhan-hang, /map, /chat, /dieu-hanh, /cai-dat")
    print("🛑 Nhấn Ctrl+C để dừng toàn bộ máy chủ, bộ điều hướng và 4 động cơ.")
    print("=" * 65)

    # Tạo sẵn cache MP3 cho các câu thông báo dẫn đường/giao hàng để phát tức thì (không delay)
    _fixed_phrases = [
        "Bé Robi đã sẵn sàng hoạt động.",
        "Bé Robi bắt đầu tuần tra các điểm trạm.",
        "Đã giao hàng thành công. Bé Robi xin phép quay về Quầy Lễ tân ạ.",
        "Dạ Shop quần áo nằm ở nhánh phía trên khu vực giữa trung tâm, có nhiều mẫu thời trang và phụ kiện đa dạng ạ. Anh/chị có thể bấm dẫn đường bên dưới để Bé Robi đưa đến tận nơi nhé!",
        "Dạ quán cà phê Katinat nằm ở khu đồ uống giữa trung tâm với các món cà phê, trà sữa và trà trái cây rất được yêu thích ạ. Anh/chị có thể mở mục Bản đồ để xem vị trí chính xác của Katinat nhé!",
        "Dạ cửa hàng gà rán KFC nằm ở khu ẩm thực phía bên trái, phục vụ gà rán, burger và combo gia đình ạ. Ngoài ra nếu anh/chị muốn uống cà phê hay trà thì có Katinat ở khu giữa nhé!",
        "Dạ Quầy Lễ tân nằm ngay tại sảnh bên phải, hỗ trợ giải đáp, giữ đồ thất lạc và phòng y tế ạ. Nhà vệ sinh (WC) nằm ngay gần khu hành lang trên cùng tầng, anh/chị xem thêm trong mục Bản đồ nhé!",
        "Dạ TTTM MegaMall mở cửa từ 09:00 sáng đến 22:00 tối tất cả các ngày trong tuần, kể cả cuối tuần và ngày lễ ạ!",
        "Dạ bãi giữ xe máy nằm ở tầng hầm B1 và bãi ô tô ở tầng hầm B2 ạ. Quý khách có hóa đơn mua sắm tại MegaMall sẽ được miễn phí 2 giờ gửi xe đầu tiên, anh/chị nhớ đổi mã ưu đãi tại Quầy Lễ tân trước khi xuống hầm nhé!",
        "Dạ anh/chị vui lòng đến Quầy Lễ tân để kiểm tra khu vực giữ đồ thất lạc và để lại thông tin mô tả đồ vật nhé. Nhân viên bảo vệ cũng sẽ hỗ trợ kiểm tra lại khu vực anh/chị vừa đi qua ạ.",
    ]
    for _st_name in ("Quầy Lễ tân", "Katinat", "KFC", "Shop quần áo"):
        _fixed_phrases.extend([
            f"Bé Robi bắt đầu dẫn đường đến {_st_name}. Xin mời anh chị đi theo em nhé.",
            f"Bé Robi bắt đầu dẫn đường đến {_st_name}.",
            f"Bé Robi đang ở ngay {_st_name} rồi ạ.",
            f"Bé Robi đã đến {_st_name} rồi ạ.",
            f"Đã nhận bưu phẩm. Bé Robi bắt đầu giao hàng đến {_st_name}.",
        ])
    pi_speaker.precache(_fixed_phrases)
    speak_on_pi("Bé Robi đã sẵn sàng hoạt động.")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[DỪNG] Đã nhận Ctrl+C -> Đang dừng toàn bộ động cơ, điều hướng và máy chủ...")
    finally:
        shutdown_all()
        try:
            httpd.server_close()
        except Exception:
            pass
        print("[OK] Đã dừng toàn bộ động cơ, giải phóng GPIO và tắt máy chủ an toàn.")


if __name__ == "__main__":
    port = 8080
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            pass
    run_server(port)

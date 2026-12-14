"""Settings storage for ReplayBuffer."""
import json
import os
import re
import threading

APP_NAME = "ReplayBuffer"
APPDATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
LOCAL_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME)
CONFIG_PATH = os.path.join(APPDATA_DIR, "config.json")
LOG_PATH = os.path.join(LOCAL_DIR, "replaybuffer.log")

SEGMENT_SECONDS = 2  # length of each rolling buffer chunk on disk

BUFFER_PRESETS = [
    (15, "15 seconds"),
    (30, "30 seconds"),
    (60, "1 minute"),
    (120, "2 minutes"),
    (300, "5 minutes"),
    (600, "10 minutes"),
    (1200, "20 minutes"),
    (1800, "30 minutes"),
    (3600, "1 hour"),
    (7200, "2 hours"),
]

# Video bitrate in Mbps for 1080p at 60 fps; scaled for other sizes/frame rates.
QUALITY_MBPS = {"low": 8, "medium": 15, "high": 25, "ultra": 40}

DEFAULTS = {
    "buffer_seconds": 300,
    # "auto": the screen the game is on, otherwise the selected monitor
    # "monitor": always the selected monitor
    # "all": every monitor stitched into one video
    "capture_mode": "auto",
    "monitor_device": "",          # e.g. \\.\DISPLAY1 ; empty = primary
    "only_when_game_running": False,
    "fps": 60,
    "resolution": "native",        # native, 2160p, 1440p, 1080p, 720p
    "quality": "high",
    "encoder": "auto",             # auto, nvenc, amf, qsv, cpu
    "codec": "h264",               # h264, hevc, av1
    "draw_mouse": True,
    "record_system_audio": True,
    "record_mic": True,
    "mic_device": "",              # empty = Windows default microphone
    "mic_volume": 1.0,
    "separate_audio_tracks": True,
    "audio_offset_ms": 0,
    "hotkey_save": "alt+f10",
    "hotkey_record": "alt+f9",
    "hotkey_toggle_buffer": "alt+shift+f10",
    "output_dir": os.path.join(os.path.expanduser("~"), "Videos", "Replays"),
    "buffer_dir": os.path.join(LOCAL_DIR, "buffer"),
    "start_with_windows": True,
    "notify_on_save": True,
    "osd_enabled": True,           # on-screen messages over games
    "osd_position": "top-right",   # top-right, top-left, bottom-right, bottom-left
    "extra_games": [],             # exe names always treated as games
    "ignored_apps": [],            # exe names never treated as games
}

_lock = threading.Lock()


def load():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                if k in DEFAULTS:
                    cfg[k] = v
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return cfg


def save(cfg):
    with _lock:
        os.makedirs(APPDATA_DIR, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG_PATH)


STATUS_PATH = os.path.join(LOCAL_DIR, "status.json")


def write_status(status):
    """The tray app's current state, read by the Settings window."""
    os.makedirs(LOCAL_DIR, exist_ok=True)
    tmp = STATUS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f)
    os.replace(tmp, STATUS_PATH)


def read_status():
    try:
        with open(STATUS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def config_mtime():
    try:
        return os.path.getmtime(CONFIG_PATH)
    except OSError:
        return 0.0


def fmt_duration(seconds):
    seconds = int(seconds)
    for value, label in BUFFER_PRESETS:
        if value == seconds:
            return label
    if seconds % 3600 == 0:
        return f"{seconds // 3600} hours"
    if seconds % 60 == 0:
        return f"{seconds // 60} minutes"
    if seconds > 60:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds} seconds"


def parse_duration(text):
    """Accepts '30', '30s', '5m', '1h', '1h30m', '5 minutes', '1 hour'."""
    t = text.strip().lower()
    for value, label in BUFFER_PRESETS:
        if t == label.lower():
            return value
    if re.fullmatch(r"\d+", t):
        return int(t)
    total = 0
    found = False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(h|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)", t):
        found = True
        n = float(num)
        if unit.startswith("h"):
            total += n * 3600
        elif unit.startswith("m"):
            total += n * 60
        else:
            total += n
    if not found:
        raise ValueError(f"Can't read a duration from {text!r}")
    return int(total)


def video_bitrate_mbps(cfg, width, height):
    base = QUALITY_MBPS.get(cfg.get("quality"), 25)
    scale = (width * height * int(cfg.get("fps", 60))) / (1920 * 1080 * 60)
    scale = max(0.3, min(scale, 4.0)) ** 0.75
    return max(2, round(base * scale))


def estimate_buffer_gb(cfg, width=1920, height=1080):
    mbps = video_bitrate_mbps(cfg, width, height) + 0.6  # + audio tracks
    return mbps * int(cfg.get("buffer_seconds", 300)) / 8 / 1000

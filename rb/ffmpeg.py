"""Locating ffmpeg and working out which hardware encoder this PC has."""
import glob
import logging
import os
import re
import shutil
import subprocess
import sys

log = logging.getLogger("ffmpeg")

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW

ENCODER_NAMES = {
    "nvenc": {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"},
    "amf": {"h264": "h264_amf", "hevc": "hevc_amf", "av1": "av1_amf"},
    "qsv": {"h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv"},
    "cpu": {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1"},
}
ENCODER_LABELS = {"auto": "Auto (best available)", "nvenc": "NVIDIA NVENC",
                  "amf": "AMD AMF", "qsv": "Intel Quick Sync", "cpu": "CPU (x264/x265)"}


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_ffmpeg():
    candidates = [
        os.path.join(app_dir(), "ffmpeg.exe"),
        os.path.join(app_dir(), "ffmpeg", "bin", "ffmpeg.exe"),
        shutil.which("ffmpeg"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
    ]
    candidates += glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet",
                                         "Packages", "*FFmpeg*", "*", "bin", "ffmpeg.exe"))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def run(args, timeout=20):
    return subprocess.run(args, capture_output=True, text=True, errors="replace",
                          timeout=timeout, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)


def encoder_works(ffmpeg, encoder):
    try:
        r = run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "color=black:s=1280x720:r=30", "-frames:v", "5",
                 "-pix_fmt", "yuv420p" if encoder.startswith("lib") else "nv12",
                 "-c:v", encoder, "-f", "null", "-"])
        return r.returncode == 0
    except Exception:
        return False


_cache = {}


def pick_encoder(ffmpeg, preference, codec):
    """Returns (family, encoder_name)."""
    key = (preference, codec)
    if key in _cache:
        return _cache[key]
    order = [preference] if preference != "auto" else ["nvenc", "amf", "qsv", "cpu"]
    if preference != "auto" and preference != "cpu":
        order.append("cpu")
    result = ("cpu", "libx264")
    for fam in order:
        for c in (codec, "h264"):
            name = ENCODER_NAMES[fam].get(c)
            if name and encoder_works(ffmpeg, name):
                result = (fam, name)
                break
        else:
            continue
        break
    _cache[key] = result
    log.info("encoder: %s (wanted %s/%s)", result[1], preference, codec)
    return result


def ddagrab_outputs(ffmpeg, monitors, max_outputs=8):
    """Maps ddagrab output_idx -> (x, y, w, h) of a Windows monitor.

    ffmpeg reports each output's size but not its desktop position, so the
    outputs are matched to monitors by size (in enumeration order on ties)."""
    sizes = {}
    for idx in range(max_outputs):
        try:
            r = run([ffmpeg, "-hide_banner", "-loglevel", "verbose", "-filter_complex",
                     f"ddagrab=output_idx={idx}:framerate=5,hwdownload,format=bgra",
                     "-frames:v", "1", "-f", "null", "-"], timeout=15)
        except Exception:
            break
        m = re.search(r"Opened dxgi output \d+ with dimensions (\d+)x(\d+)", r.stderr)
        if r.returncode != 0 or not m:
            break
        sizes[idx] = (int(m.group(1)), int(m.group(2)))
    unused = list(monitors)
    found = {}
    for idx, (w, h) in sizes.items():
        mon = next((m for m in unused if (m["w"], m["h"]) == (w, h)), None) \
            or next((m for m in unused if (m["h"], m["w"]) == (w, h)), None)
        if mon:
            unused.remove(mon)
            found[idx] = (mon["x"], mon["y"], w, h)
    log.info("ddagrab outputs: %s -> %s", sizes, found)
    return found

"""The rolling replay buffer.

ffmpeg records the screen (Desktop Duplication, GPU encoded) plus the audio
pipes into 2-second MPEG-TS chunks on disk. A janitor deletes chunks older
than the buffer length. Saving a replay stitches the newest chunks into an
MP4 without re-encoding, so it is near-instant even for long buffers."""
import datetime
import glob
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time

from . import audio, config, winapi
from .ffmpeg import NO_WINDOW, pick_encoder

log = logging.getLogger("recorder")

SEG = config.SEGMENT_SECONDS
RES_HEIGHT = {"2160p": 2160, "1440p": 1440, "1080p": 1080, "720p": 720}


def safe_name(text, fallback="Desktop"):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text or "").strip(" .")
    return (text or fallback)[:80]


class Recorder:
    def __init__(self, ffmpeg_path, on_event=None):
        self.ffmpeg = ffmpeg_path
        self.on_event = on_event or (lambda kind, msg: None)
        self.cfg = None
        self.target = None  # list of (output_idx, (x, y, w, h))
        self.proc = None
        self.session_dir = None
        self.sources = []
        self.pumps = []
        self.started_at = 0.0
        self.manual_start_idx = None
        self.manual_started_at = 0.0
        self._pins = {}
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._janitor = None
        self._watch = None
        self._intentional_stop = False
        self.last_error = ""
        self.encoder = ""

    # ------------------------------------------------------------ state
    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    @property
    def manual_recording(self):
        return self.manual_start_idx is not None

    def buffered_seconds(self):
        if not self.running:
            return 0
        return min(time.time() - self.started_at, int(self.cfg["buffer_seconds"]))

    # ------------------------------------------------------------ start / stop
    def start(self, cfg, target):
        with self._lock:
            self.stop()
            self.cfg = dict(cfg)
            self.target = target
            self._intentional_stop = False
            self._cleanup_old_sessions()
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            self.session_dir = os.path.join(cfg["buffer_dir"], f"session-{stamp}")
            os.makedirs(self.session_dir, exist_ok=True)

            # audio_inputs: list of (kind, ffmpeg input args), in ffmpeg input order
            self.sources, self.pumps, self.audio_inputs = [], [], []
            if cfg["record_system_audio"]:
                src = audio.AudioSource("system")
                try:
                    src.open()
                    pipe = rf"\\.\pipe\ReplayBuffer_system_{os.getpid()}_{int(time.time() * 1000)}"
                    pump = audio.PipePump(src, pipe)
                    self.sources.append(src)
                    self.pumps.append(pump)
                    self.audio_inputs.append(("system", ["-f", "s16le", "-ar", str(src.rate),
                                                         "-ac", str(src.channels), "-i", pipe]))
                except Exception as e:
                    log.warning("could not open system audio: %s", e)
                    self.on_event("warn", f"Couldn't capture game/system sound: {e}")
                    src.close()
            if cfg["record_mic"]:
                mic = audio.resolve_microphone(cfg.get("mic_device", ""), self.ffmpeg)
                if mic:
                    log.info("mic audio: %s", mic)
                    self.audio_inputs.append(("mic", ["-f", "dshow", "-audio_buffer_size", "50",
                                                      "-i", f"audio={mic}"]))
                else:
                    self.on_event("warn", "No microphone found, recording without it.")

            args = self._build_command()
            log.info("ffmpeg: %s", subprocess.list2cmdline(args))
            for p in self.pumps:
                p.start()
            self._stderr_path = os.path.join(self.session_dir, "ffmpeg.log")
            self._stderr = open(self._stderr_path, "w", encoding="utf-8", errors="replace")
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=self._stderr, creationflags=NO_WINDOW | 0x00008000)  # ABOVE_NORMAL
            if not winapi.kill_with_app(self.proc._handle):
                log.warning("couldn't tie ffmpeg to the app's lifetime")
            threading.Thread(target=self._prioritize, args=(self.proc,), daemon=True,
                             name="gpu-priority").start()
            self.started_at = time.time()
            self._stop_evt.clear()
            self._janitor = threading.Thread(target=self._janitor_loop, daemon=True, name="janitor")
            self._janitor.start()
            self._watch = threading.Thread(target=self._watch_loop, args=(self.proc,), daemon=True, name="watch")
            self._watch.start()

    @staticmethod
    def _prioritize(proc):
        level = winapi.raise_gpu_priority(proc._handle)
        if level:
            log.info("ffmpeg GPU priority: %s", level)
        elif proc.poll() is None:
            log.warning("couldn't raise ffmpeg's GPU priority; clips may stutter while a game maxes the GPU")

    def stop(self):
        with self._lock:
            if self.manual_recording:
                self.stop_manual_recording(wait=True)
            self._intentional_stop = True
            self._stop_evt.set()
            proc, self.proc = self.proc, None
            if proc and proc.poll() is None:
                try:
                    proc.stdin.write(b"q")
                    proc.stdin.flush()
                    proc.stdin.close()
                except Exception:
                    pass
                for p in self.pumps:
                    p.stop()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
            for p in self.pumps:
                p.stop()
            for s in self.sources:
                s.close()
            self.pumps, self.sources = [], []
            if getattr(self, "_stderr", None):
                self._stderr.close()
                self._stderr = None

    def _watch_loop(self, proc):
        proc.wait()
        if self._intentional_stop or proc is not self.proc:
            return
        tail = ""
        try:
            with open(self._stderr_path, "r", encoding="utf-8", errors="replace") as f:
                tail = f.read()[-600:].strip()
        except Exception:
            pass
        self.last_error = tail or f"ffmpeg exited with code {proc.returncode}"
        log.error("ffmpeg stopped unexpectedly: %s", self.last_error)
        self.on_event("crashed", self.last_error)

    # ------------------------------------------------------------ command line
    def _build_command(self):
        cfg = self.cfg
        fps = int(cfg["fps"])
        family, encoder = pick_encoder(self.ffmpeg, cfg["encoder"], cfg["codec"])
        self.encoder = encoder

        rects = [r for _, r in self.target]
        xs = [r[0] for r in rects]
        ys = [r[1] for r in rects]
        total_w = max(r[0] + r[2] for r in rects) - min(xs)
        total_h = max(r[1] + r[3] for r in rects) - min(ys)
        out_w, out_h = total_w, total_h
        want_h = RES_HEIGHT.get(cfg["resolution"])
        if want_h and want_h < out_h:
            out_w, out_h = out_w * want_h / out_h, want_h
        max_w = 4096 if encoder.startswith(("h264", "libx264")) else 8192  # codec limits
        if out_w > max_w:
            out_w, out_h = max_w, out_h * max_w / out_w
        out_w, out_h = int(out_w) // 2 * 2, int(out_h) // 2 * 2
        scale = f",scale={out_w}:{out_h}:flags=bicubic" if (out_w, out_h) != (total_w, total_h) else ""

        dm = 1 if cfg["draw_mouse"] else 0
        zero_copy = family in ("nvenc", "amf") and len(self.target) == 1 and not scale
        sw_fmt = "bgr0" if family == "nvenc" else "nv12" if family in ("amf", "qsv") else "yuv420p"
        if len(self.target) == 1:
            idx = self.target[0][0]
            vgraph = f"ddagrab=output_idx={idx}:framerate={fps}:draw_mouse={dm}"
            if not zero_copy:
                vgraph += f",hwdownload,format=bgra{scale},format={sw_fmt}"
            vgraph += "[v]"
        else:
            parts, layout = [], []
            for k, (idx, r) in enumerate(self.target):
                parts.append(f"ddagrab=output_idx={idx}:framerate={fps}:draw_mouse={dm},"
                             f"hwdownload,format=bgra[m{k}]")
                layout.append(f"{r[0] - min(xs)}_{r[1] - min(ys)}")
            ins = "".join(f"[m{k}]" for k in range(len(self.target)))
            parts.append(f"{ins}xstack=inputs={len(self.target)}:layout={'|'.join(layout)}:fill=black"
                         f"{scale},format={sw_fmt}[v]")
            vgraph = ";".join(parts)

        args = [self.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats", "-y"]
        offset = int(cfg.get("audio_offset_ms", 0))
        for kind, in_args in self.audio_inputs:
            if offset:
                args += ["-itsoffset", f"{offset / 1000:.3f}"]
            args += in_args
        args += ["-filter_complex", vgraph]

        amaps, titles = [], []
        kinds = [k for k, _ in self.audio_inputs]
        if kinds:
            norm = "aresample=48000:async=1000,aformat=sample_fmts=fltp:channel_layouts=stereo"
            agraph = []
            separate = cfg["separate_audio_tracks"] and len(kinds) > 1
            labels = []
            for i, kind in enumerate(kinds):
                vol = f",volume={float(cfg.get('mic_volume', 1.0)):.2f}" if kind == "mic" else ""
                if separate:
                    agraph.append(f"[{i}:a]{norm}{vol},asplit=2[{kind}a][{kind}b]")
                    labels.append(f"[{kind}a]")
                else:
                    agraph.append(f"[{i}:a]{norm}{vol}[{kind}a]")
                    labels.append(f"[{kind}a]")
            if len(kinds) > 1:
                agraph.append(f"{''.join(labels)}amix=inputs={len(kinds)}:normalize=0:duration=longest[mix]")
                amaps.append("[mix]")
                titles.append("Game + Mic")
                if separate:
                    for kind in kinds:
                        amaps.append(f"[{kind}b]")
                        titles.append("Game / system audio" if kind == "system" else "Microphone")
            else:
                amaps.append(labels[0])
                titles.append("Game / system audio" if kinds[0] == "system" else "Microphone")
            args += ["-filter_complex", ";".join(agraph)]
        self.audio_titles = titles

        args += ["-map", "[v]"]
        for m in amaps:
            args += ["-map", m]

        mbps = config.video_bitrate_mbps(cfg, out_w, out_h)
        gop = fps * SEG
        rate = ["-b:v", f"{mbps}M", "-maxrate", f"{int(mbps * 1.5)}M", "-bufsize", f"{mbps * 2}M"]
        if family == "nvenc":
            args += ["-c:v", encoder, "-preset", "p4", "-tune", "hq", "-rc", "vbr", *rate,
                     "-g", str(gop), "-bf", "0", "-forced-idr", "1"]
        elif family == "amf":
            args += ["-c:v", encoder, "-usage", "lowlatency", "-quality", "balanced",
                     "-rc", "vbr_peak", *rate, "-g", str(gop), "-bf", "0"]
        elif family == "qsv":
            args += ["-c:v", encoder, "-preset", "faster", *rate, "-g", str(gop), "-bf", "0"]
        else:
            args += ["-c:v", encoder, "-preset", "veryfast", *rate, "-g", str(gop), "-bf", "0"]
        args += ["-force_key_frames", f"expr:gte(t,n_forced*{SEG})"]
        if amaps:
            args += ["-c:a", "aac", "-b:a", "160k"]
        args += ["-f", "segment", "-segment_time", str(SEG), "-segment_format", "mpegts",
                 os.path.join(self.session_dir, "seg_%06d.ts")]
        return args

    # ------------------------------------------------------------ buffer housekeeping
    def _segments(self, session_dir=None):
        d = session_dir or self.session_dir
        if not d:
            return []
        return sorted(glob.glob(os.path.join(d, "seg_*.ts")))

    @staticmethod
    def _seg_index(path):
        return int(os.path.basename(path)[4:10])

    def _janitor_loop(self):
        while not self._stop_evt.wait(3):
            try:
                segs = self._segments()
                keep = math.ceil(int(self.cfg["buffer_seconds"]) / SEG) + 3
                old = segs[:-keep] if len(segs) > keep else []
                pins = list(self._pins.values())
                if self.manual_start_idx is not None:
                    pins.append(self.manual_start_idx)
                pinned_from = min(pins) if pins else 10 ** 9
                for p in old:
                    if self._seg_index(p) >= pinned_from:
                        break
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                free = winapi.free_disk_gb(self.session_dir)
                if free is not None and free < 2:
                    self.on_event("warn", f"Low disk space for the replay buffer ({free:.1f} GB free).")
            except Exception:
                log.exception("janitor")

    def _cleanup_old_sessions(self):
        base = self.cfg["buffer_dir"]
        for d in glob.glob(os.path.join(base, "session-*")):
            shutil.rmtree(d, ignore_errors=True)

    # ------------------------------------------------------------ saving
    def has_footage(self):
        return bool(self._segments())

    def save_replay(self, label, seconds=None):
        """Saves the last `seconds` of the buffer in a background thread.

        If instant replay was switched off, the chunks from before it stopped
        are still on disk (until it's turned back on), so those get saved."""
        if not self.running and not self.has_footage():
            self.on_event("error", "Instant replay is off, so there's nothing to save")
            return False
        seconds = int(seconds or self.cfg["buffer_seconds"])
        segs = self._segments()
        need = math.ceil(seconds / SEG) + 1
        chosen = segs[-need:]
        if not chosen:
            self.on_event("error", "Nothing captured yet, try again in a few seconds")
            return False
        token = object()
        self._pins[token] = self._seg_index(chosen[0])
        threading.Thread(target=self._export, args=(chosen, label, "", token), daemon=True).start()
        return True

    def start_manual_recording(self):
        if not self.running:
            self.on_event("fatal", "Capture isn't running, so the recording can't start.")
            return False
        segs = self._segments()
        self.manual_start_idx = self._seg_index(segs[-1]) if segs else 0
        self.manual_started_at = time.time()
        return True

    def stop_manual_recording(self, label="Desktop", wait=False):
        if self.manual_start_idx is None:
            return
        start = self.manual_start_idx
        token = object()
        self._pins[token] = start
        self.manual_start_idx = None
        chosen = [s for s in self._segments() if self._seg_index(s) >= start]
        t = threading.Thread(target=self._export, args=(chosen, label, " Recording", token), daemon=True)
        t.start()
        if wait:
            t.join()

    def _export(self, segs, label, suffix, token):
        try:
            game = safe_name(label)
            folder = os.path.join(self.cfg["output_dir"], game)
            os.makedirs(folder, exist_ok=True)
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H-%M-%S")
            out = os.path.join(folder, f"{game}{suffix} {stamp}.mp4")
            listfile = os.path.join(self.session_dir or folder, f"concat_{id(token)}.txt")
            with open(listfile, "w", encoding="utf-8") as f:
                for s in segs:
                    f.write("file '" + s.replace("\\", "/").replace("'", "'\\''") + "'\n")
            args = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "concat", "-safe", "0", "-i", listfile,
                    "-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero",
                    "-movflags", "+faststart"]
            for i, t in enumerate(getattr(self, "audio_titles", [])):
                args += [f"-metadata:s:a:{i}", f"title={t}", f"-metadata:s:a:{i}", f"handler_name={t}"]
            args += ["-metadata", f"title={game}", out]
            r = subprocess.run(args, capture_output=True, text=True, errors="replace",
                               creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
            try:
                os.remove(listfile)
            except OSError:
                pass
            if r.returncode != 0 or not os.path.exists(out):
                log.error("save failed: %s", r.stderr)
                self.on_event("error", "Saving the clip failed. See the log for details.")
                return
            log.info("saved %s (%d segments)", out, len(segs))
            self.on_event("saved_recording" if suffix else "saved", out)
        except Exception as e:
            log.exception("export")
            self.on_event("error", f"Saving the clip failed: {e}")
        finally:
            self._pins.pop(token, None)

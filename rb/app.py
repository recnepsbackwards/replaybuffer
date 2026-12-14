"""Tray app: ties together the recorder, game detection, hotkeys and settings."""
import logging
import os
import subprocess
import sys
import threading
import time

import pystray
from PIL import Image, ImageDraw

from . import autostart, config, winapi
from .ffmpeg import ddagrab_outputs, find_ffmpeg
from .gamedetect import GameWatcher
from .hotkeys import HotkeyManager, pretty
from .overlay import Overlay
from .recorder import Recorder

# what to say on screen when a tray/Settings switch changes: key -> (on text, off text)
SETTING_MESSAGES = {
    "record_mic": ("Microphone on", "Microphone off"),
    "only_when_game_running": ("Only capturing while a game runs", "Capturing all the time"),
    "start_with_windows": ("Will start with Windows", "Won't start with Windows"),
    "osd_enabled": ("On-screen messages on", "On-screen messages off"),
}
CAPTURE_MESSAGES = {"auto": "Capturing the game's screen",
                    "monitor": "Capturing the selected screen",
                    "all": "Capturing all screens"}

log = logging.getLogger("app")

CAPTURE_KEYS = {"capture_mode", "monitor_device", "fps", "resolution", "quality", "encoder", "codec",
                "draw_mouse", "record_system_audio", "record_mic", "mic_device", "mic_volume",
                "separate_audio_tracks", "audio_offset_ms", "buffer_dir"}


def make_icon(state):
    """state: on, recording, off, error"""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 10, 62, 54), radius=10, fill=(32, 34, 40, 255))
    colors = {"on": (46, 204, 113), "recording": (231, 76, 60), "off": (130, 130, 130),
              "error": (241, 196, 15)}
    c = colors[state]
    d.ellipse((18, 18, 46, 46), fill=c)
    if state == "on":  # replay arrow look: a ring
        d.ellipse((25, 25, 39, 39), fill=(32, 34, 40, 255))
    return img


class App:
    def __init__(self):
        self.cfg = config.load()
        self.ffmpeg = find_ffmpeg()
        self.recorder = Recorder(self.ffmpeg, self._on_recorder_event) if self.ffmpeg else None
        # a hotkey that can't be registered means Alt+F10 won't save, so it counts as an error
        self.hotkeys = HotkeyManager(on_error=lambda m: self.show("error", "Hotkey problem", m))
        self.overlay = Overlay(lambda: self.cfg)
        self.game = None
        self.enabled = True            # the user's on/off switch for instant replay
        # Game-only mode: the user asked to capture the desktop anyway (cleared when a game starts)
        self.desktop_override = False
        self._override_for_recording = False  # override was switched on just for Alt+F9
        self._session_label = "Desktop"  # what the current/last buffer session captured
        self._outputs = None
        self._cfg_mtime = config.config_mtime()
        self._lock = threading.RLock()
        self._restart_attempts = 0
        self.icon = pystray.Icon("ReplayBuffer", make_icon("off"), "ReplayBuffer", menu=self._menu())

    # ------------------------------------------------------------ menu
    def _menu(self):
        M = pystray.MenuItem

        def buffer_item(seconds, label):
            return M(label, lambda: self._set_buffer(seconds),
                     checked=lambda _: int(self.cfg["buffer_seconds"]) == seconds, radio=True)

        return pystray.Menu(
            M(lambda _: self._status_text(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            M(lambda _: f"Save replay\t{pretty(self.cfg['hotkey_save'])}", lambda: self.save_replay()),
            M(lambda _: ("Stop recording" if self._manual() else "Start recording")
              + f"\t{pretty(self.cfg['hotkey_record'])}", lambda: self.toggle_record()),
            M(lambda _: self._toggle_label() + f"\t{pretty(self.cfg['hotkey_toggle_buffer'])}",
              lambda: self.toggle_enabled()),
            M("Replay length", pystray.Menu(*[buffer_item(s, l) for s, l in config.BUFFER_PRESETS])),
            M("Capture", pystray.Menu(
                M("Game's screen (auto), else main screen", lambda: self._set("capture_mode", "auto"),
                  checked=lambda _: self.cfg["capture_mode"] == "auto", radio=True),
                M("Selected screen only", lambda: self._set("capture_mode", "monitor"),
                  checked=lambda _: self.cfg["capture_mode"] == "monitor", radio=True),
                M("All screens", lambda: self._set("capture_mode", "all"),
                  checked=lambda _: self.cfg["capture_mode"] == "all", radio=True),
                pystray.Menu.SEPARATOR,
                M("Only while a game is running", lambda: self._set(
                    "only_when_game_running", not self.cfg["only_when_game_running"]),
                  checked=lambda _: self.cfg["only_when_game_running"]),
            )),
            M("Record microphone", lambda: self._set("record_mic", not self.cfg["record_mic"]),
              checked=lambda _: self.cfg["record_mic"]),
            M("On-screen messages", lambda: self._set("osd_enabled", not self.cfg["osd_enabled"]),
              checked=lambda _: self.cfg["osd_enabled"]),
            pystray.Menu.SEPARATOR,
            M("Open clips folder", lambda: self.open_clips()),
            M("Settings…", lambda: self.open_settings(), default=True),  # left-click opens this
            M("Start with Windows", lambda: self._set("start_with_windows", not self.cfg["start_with_windows"]),
              checked=lambda _: self.cfg["start_with_windows"]),
            pystray.Menu.SEPARATOR,
            M("Quit", lambda: self.quit()),
        )

    def _manual(self):
        return bool(self.recorder and self.recorder.manual_recording)

    def _game_only(self):
        return bool(self.cfg["only_when_game_running"])

    def _waiting_for_game(self):
        """Game-only mode with no game: nothing is being captured unless overridden."""
        return (self.enabled and self._game_only() and not self.game
                and not self.desktop_override)

    def _toggle_label(self):
        if self.enabled and self._game_only() and not self.game:
            return "Stop desktop capture" if self.desktop_override else "Capture desktop now"
        return "Turn instant replay off" if self.enabled else "Turn instant replay on"

    def _status_text(self):
        if not self.ffmpeg:
            return "FFmpeg not found: see README"
        r = self.recorder
        if self._manual():
            mins = int(time.time() - r.manual_started_at) // 60
            return f"● Recording ({mins} min so far)"
        if r.running:
            what = self.game["name"][:30] if self.game else (
                "Desktop (manual)" if self.desktop_override else "Desktop")
            return f"Instant replay on: {config.fmt_duration(self.cfg['buffer_seconds'])} · {what}"
        if not self.enabled:
            return "Instant replay off"
        if self.cfg["only_when_game_running"]:
            return "Waiting for a game…"
        if r.last_error:
            return "Capture error: see log"
        return "Starting…"

    def _refresh_icon(self):
        r = self.recorder
        if not self.ffmpeg or (r and r.last_error and not r.running):
            state = "error"
        elif self._manual():
            state = "recording"
        elif r and r.running:
            state = "on"
        else:
            state = "off"
        self.icon.icon = make_icon(state)
        self.icon.title = "ReplayBuffer: " + self._status_text()
        self._write_status(state)
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def _write_status(self, state):
        """Share the tray status with the Settings window (a separate process)."""
        status = {"pid": os.getpid(), "state": state, "text": self._status_text()}
        if status == getattr(self, "_last_status", None):
            return
        self._last_status = status
        try:
            config.write_status(status)
        except OSError:
            log.debug("couldn't write status", exc_info=True)

    # ------------------------------------------------------------ actions
    # Only these reach the screen: a clip was saved, or something went wrong. Everything
    # else (on/off, game detected, setting changes...) is assumed to work and only logged.
    SHOWN_KINDS = {"saved", "error"}

    def show(self, kind, title, subtitle=""):
        """On-screen message over the game (falls back to a Windows notification)."""
        if kind not in self.SHOWN_KINDS:
            log.info("event: %s | %s", title, subtitle)
            return
        log.info("message: %s | %s", title, subtitle)
        if self.cfg.get("osd_enabled", True):
            self.overlay.show(kind, title, subtitle, monitor=self._osd_monitor(),
                              seconds=5.0 if kind in ("warn", "error") else 3.0)
        if kind == "error" or not self.cfg.get("osd_enabled", True):
            try:
                self.icon.notify(subtitle or title, title if subtitle else "ReplayBuffer")
            except Exception:
                pass

    def notify(self, msg, title="ReplayBuffer"):
        self.show("info", title if title != "ReplayBuffer" else msg, msg if title != "ReplayBuffer" else "")

    def _osd_monitor(self):
        """The screen you're looking at: the game's, else the one being recorded."""
        if self.game and self.game.get("monitor"):
            return self.game["monitor"]
        r = self.recorder
        if r and r.running and r.target and len(r.target) == 1:
            x, y, w, h = r.target[0][1]
            return {"x": x, "y": y, "w": w, "h": h}
        return None

    def _dur(self):
        return config.fmt_duration(self.cfg["buffer_seconds"])

    def save_replay(self):
        r = self.recorder
        if not r:
            return
        was_running = r.running
        # A stopped buffer still holds what it captured (e.g. the game that just closed)
        label = self._label() if was_running else self._session_label
        # Say it's saved right away; a message only follows if saving fails.
        if r.save_replay(label) and self.cfg.get("notify_on_save", True):
            self.show("saved", "Replay saved", f"Last {self._dur()} · {label}")

    def toggle_record(self):
        r = self.recorder
        if not r:
            return
        if r.manual_recording:
            label = getattr(self, "_rec_label", None) or self._label()
            just_for_recording = self._override_for_recording
            self._override_for_recording = False

            def finish():
                # Save first, then let the buffer stop if nothing needs it any more (e.g. the
                # game closed mid-recording, or desktop capture was only on for this
                # recording). Waiting for the export keeps its chunks from being cleared.
                r.stop_manual_recording(label, wait=True)
                if just_for_recording and not self.game:
                    self.desktop_override = False
                self._ensure_running(announce=False)
            threading.Thread(target=finish, daemon=True).start()
            if self.cfg.get("notify_on_save", True):
                self.show("saved", "Recording saved", label)
        else:
            if not r.running and self.enabled is False:
                self.enabled = True
                self._ensure_running(force=True)
            elif not r.running and self._waiting_for_game():
                # Game-only mode with no game: Alt+F9 is a manual override for the desktop
                self.desktop_override = True
                self._override_for_recording = True
                self._ensure_running(force=True)
            self._rec_label = self._label()
            if r.start_manual_recording():
                self.show("recording", "Recording started",
                          f"{pretty(self.cfg['hotkey_record'])} to stop · {self._label()}")
        self._refresh_icon()
    def toggle_enabled(self):
        hk = self.cfg["hotkey_toggle_buffer"]
        # Game-only mode with no game running: the hotkey is the desktop override.
        if self.enabled and self._game_only() and not self.game:
            if self._manual():
                self.show("warn", "Recording in progress",
                          f"{pretty(self.cfg['hotkey_record'])} stops it first")
                return
            self.desktop_override = not self.desktop_override
            self._override_for_recording = False
            if self.desktop_override:
                self.show("on", "Capturing the desktop",
                          f"Game-only mode overridden · {pretty(hk)} to stop")
            else:
                self.show("off", "Desktop capture off",
                          "Waiting for a game · Alt+F10 still saves what was captured")
            self._ensure_running(force=True, announce=False)
            return
        self.enabled = not self.enabled
        if self.enabled and self._waiting_for_game():
            self.show("on", "Instant replay on: waiting for a game",
                      f"Starts when you launch one · {pretty(hk)} captures the desktop")
        elif self.enabled:
            self.show("on", "Instant replay on",
                      f"Keeping the last {self._dur()} · {pretty(self.cfg['hotkey_save'])} to save")
        else:
            self.show("off", "Instant replay off",
                      (f"{pretty(hk)} turns it back on" if hk else "Use the tray icon to turn it back on"))
        self._ensure_running(force=True)

    def open_clips(self):
        os.makedirs(self.cfg["output_dir"], exist_ok=True)
        os.startfile(self.cfg["output_dir"])

    def open_settings(self):
        # Already open (e.g. a second click on the tray icon): bring it to the front instead
        p = getattr(self, "_settings_proc", None)
        if p and p.poll() is None:
            import ctypes
            u = ctypes.windll.user32
            u.FindWindowW.restype = ctypes.c_void_p
            hwnd = u.FindWindowW(None, "ReplayBuffer Settings")
            if hwnd:
                u.ShowWindow(ctypes.c_void_p(hwnd), 9)  # SW_RESTORE
                u.SetForegroundWindow(ctypes.c_void_p(hwnd))
            return
        if getattr(sys, "frozen", False):
            args = [sys.executable, "--settings"]
        else:
            exe = sys.executable
            pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
            args = [pyw if os.path.exists(pyw) else exe, os.path.abspath(sys.argv[0]), "--settings"]
        self._settings_proc = subprocess.Popen(args)

    def quit(self):
        self._quitting = True
        self.hotkeys.stop()
        if self.recorder:
            self.recorder.stop()
        self.icon.stop()

    def _label(self):
        return self.game["name"] if self.game else "Desktop"

    def _save_cfg(self):
        config.save(self.cfg)
        self._cfg_mtime = config.config_mtime()  # don't re-apply our own change

    def _set(self, key, value):
        self.cfg[key] = value
        self._save_cfg()
        if key == "only_when_game_running" and not value:
            self.desktop_override = False
        if key in SETTING_MESSAGES:
            on, off = SETTING_MESSAGES[key]
            self.show("info", on if value else off)
        elif key == "capture_mode":
            self.show("info", CAPTURE_MESSAGES.get(value, "Capture changed"))
        self._apply_config(changed={key})

    def _set_buffer(self, seconds):
        self.cfg["buffer_seconds"] = seconds
        self._save_cfg()
        if self.recorder and self.recorder.cfg:
            self.recorder.cfg["buffer_seconds"] = seconds  # takes effect without a restart
        self.show("info", f"Replay length: {config.fmt_duration(seconds)}",
                  f"{pretty(self.cfg['hotkey_save'])} saves the last {config.fmt_duration(seconds)}")
        self._refresh_icon()

    # ------------------------------------------------------------ capture target
    def _outputs_map(self):
        mons = winapi.list_monitors()
        key = tuple((m["x"], m["y"], m["w"], m["h"]) for m in mons)
        if self._outputs is None or self._outputs[0] != key:  # re-probe when screens change
            self._outputs = (key, ddagrab_outputs(self.ffmpeg, mons))
        return self._outputs[1], mons

    def _target(self):
        """List of (ddagrab output index, (x, y, w, h)) to capture."""
        known, mons = self._outputs_map()
        if not known:
            known = {0: (0, 0, 1920, 1080)}
        if self.cfg["capture_mode"] == "all":
            return sorted(known.items())

        def idx_for(mon):
            for i, r in known.items():
                if mon and r[0] == mon["x"] and r[1] == mon["y"]:
                    return i
            return None

        want = None
        if self.cfg["capture_mode"] == "auto" and self.game and self.game.get("monitor"):
            want = idx_for(self.game["monitor"])
        if want is None and self.cfg.get("monitor_device"):
            want = idx_for(next((m for m in mons if m["device"] == self.cfg["monitor_device"]), None))
        if want is None:
            want = idx_for(next((m for m in mons if m["primary"]), None))
        if want is None:
            want = min(known)
        return [(want, known[want])]

    def _should_run(self):
        if not self.enabled or not self.recorder:
            return False
        if self._game_only():
            # Stop as soon as the game closes, freeing the mic and screen right away.
            # Alt+F10 can still save the footage from the stopped session.
            return bool(self.game or self.desktop_override)
        return True

    def _ensure_running(self, force=False, announce=True):
        with self._lock:
            r = self.recorder
            if not r:
                self._refresh_icon()
                return
            if self._should_run():
                target = self._target()
                if force or not r.running or r.target != target:
                    try:
                        r.start(self.cfg, target)
                        r.last_error = ""
                        log.info("buffer started on %s", target)
                    except Exception as e:
                        log.exception("start failed")
                        r.last_error = str(e)
                        self.show("error", "Couldn't start capture", str(e))
                if r.running:  # remembered so a save after the buffer stops is named right
                    self._session_label = self._label()
            elif r.running and not r.manual_recording:
                r.stop()
                log.info("buffer stopped")
                if announce and self.enabled and self._game_only():
                    hk = self.cfg["hotkey_toggle_buffer"]
                    self.show("off", "Instant replay paused",
                              "No game running" + (f" · {pretty(hk)} captures the desktop" if hk else ""))
        self._refresh_icon()

    # ------------------------------------------------------------ events
    def _on_game(self, game):
        prev = self.game
        self.game = game
        announce = True
        if game:
            # the game takes over from a manual desktop capture; once it closes we wait again
            if not self._override_for_recording:
                self.desktop_override = False
            log.info("game detected: %s (%s)", game["name"], game["exe"])
            if not prev or prev["pid"] != game["pid"]:
                state = "Instant replay on" if self.enabled else "Instant replay is OFF"
                self.show("game" if self.enabled else "warn", f"{game['name']} detected",
                          f"{state} · {pretty(self.cfg['hotkey_save'])} saves the last {self._dur()}")
        else:
            log.info("game closed: %s", prev and prev["name"])
            if (prev and self._game_only() and self.enabled and not self.desktop_override
                    and not self._manual()):
                self.show("off", f"{prev['name']} closed: instant replay paused",
                          f"{pretty(self.cfg['hotkey_save'])} still saves the last {self._dur()}")
                announce = False
        # don't cut off a manual recording by switching screens mid-way
        if not self._manual():
            self._ensure_running(announce=announce)
        else:
            self._refresh_icon()

    def _on_recorder_event(self, kind, msg):
        if kind in ("saved", "saved_recording"):
            pass  # already announced when the hotkey was pressed

        elif kind == "crashed":
            self._refresh_icon()
            if getattr(self, "_quitting", False):
                return  # FFmpeg ending because we're quitting isn't an error
            self._restart_attempts += 1
            if self._restart_attempts <= 3:
                self.show("warn", "Capture stopped", "Restarting…")
                threading.Timer(3 * self._restart_attempts, lambda: self._ensure_running(force=True)).start()
            else:
                self.show("error", "Capture stopped and couldn't restart",
                          "Nothing is being recorded. Open Settings to change the encoder, or check the log")
        elif kind == "error":
            self.show("error", "Couldn't save the clip", msg)
        elif kind == "fatal":
            self.show("error", "Couldn't start recording", msg)
        else:
            self.show("warn", msg)

    def _apply_config(self, changed=None):
        old = self.recorder.cfg if self.recorder and self.recorder.cfg else {}
        if changed is None:
            changed = {k for k in self.cfg if old.get(k) != self.cfg.get(k)}
        self._bind_hotkeys()
        autostart.set_enabled(self.cfg["start_with_windows"])
        if self.recorder and self.recorder.cfg:
            self.recorder.cfg["buffer_seconds"] = self.cfg["buffer_seconds"]
            self.recorder.cfg["output_dir"] = self.cfg["output_dir"]
        restart = bool(changed & CAPTURE_KEYS)
        self._ensure_running(force=restart and not self._manual())

    def _config_watch(self):
        while True:
            time.sleep(2)
            m = config.config_mtime()
            if m != self._cfg_mtime:
                self._cfg_mtime = m
                new = config.load()
                if new != self.cfg:
                    log.info("settings changed")
                    self.cfg = new
                    self.show("info", "Settings applied",
                              f"Replay length {self._dur()} · {pretty(self.cfg['hotkey_save'])} to save")
                    self._apply_config()

    def _tick(self):
        while True:
            time.sleep(5)
            if self.recorder and self.recorder.running:
                self._restart_attempts = 0
            self._refresh_icon()

    def _bind_hotkeys(self):
        self.hotkeys.set({
            self.cfg["hotkey_save"]: self.save_replay,
            self.cfg["hotkey_record"]: self.toggle_record,
            self.cfg["hotkey_toggle_buffer"]: self.toggle_enabled,
        })

    # ------------------------------------------------------------ main
    def _startup(self, icon):
        icon.visible = True
        if not self.ffmpeg:
            self._refresh_icon()
            self.show("error", "FFmpeg not found", "Nothing can be recorded yet. See the README.")
            return
        if self.cfg["start_with_windows"] and not autostart.is_enabled():
            autostart.set_enabled(True)
        self._bind_hotkeys()
        self.watcher = GameWatcher(lambda: self.cfg, self._on_game)
        self.watcher.start()
        threading.Thread(target=self._config_watch, daemon=True).start()
        threading.Thread(target=self._tick, daemon=True).start()
        self._ensure_running()
        if self.recorder.running:
            self.show("on", "Instant replay on",
                      f"Keeping the last {self._dur()} · {pretty(self.cfg['hotkey_save'])} to save")
        elif self._waiting_for_game():
            hk = self.cfg["hotkey_toggle_buffer"]
            self.show("on", "Instant replay on: waiting for a game",
                      "Starts when you launch one" + (f" · {pretty(hk)} captures the desktop" if hk else ""))

    def run(self):
        self.icon.run(setup=self._startup)

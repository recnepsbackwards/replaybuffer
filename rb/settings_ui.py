"""Settings window (runs as its own process; the tray app picks up saved changes)."""
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import autostart, config, hotkeys, winapi
from .ffmpeg import ENCODER_LABELS

RES_CHOICES = [("native", "Native (full size)"), ("2160p", "2160p (4K)"), ("1440p", "1440p"),
               ("1080p", "1080p"), ("720p", "720p")]
QUALITY_CHOICES = [("low", "Low: small files"), ("medium", "Medium"), ("high", "High"),
                   ("ultra", "Ultra: large files")]
CODEC_CHOICES = [("h264", "H.264 (plays everywhere)"), ("hevc", "HEVC / H.265 (smaller)"),
                 ("av1", "AV1 (smallest, RTX 40+)")]
MODE_CHOICES = [("auto", "The game's screen (auto-detect), otherwise the screen below"),
                ("monitor", "Always the screen below"),
                ("all", "All screens together")]


def run():
    winapi.set_dpi_aware()
    cfg = config.load()
    root = tk.Tk()
    root.title("ReplayBuffer Settings")
    root.resizable(False, False)
    try:
        root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    except Exception:
        pass
    style = ttk.Style()
    try:
        style.theme_use("vista")
    except Exception:
        pass

    # ---------------------------------------------------------- live status
    status_bar = ttk.Frame(root, padding=(12, 10, 12, 0))
    status_bar.pack(fill="x")
    dot = tk.Canvas(status_bar, width=14, height=14, highlightthickness=0, bd=0)
    dot.pack(side="left", padx=(0, 8))
    dot_id = dot.create_oval(1, 1, 13, 13, fill="#888", outline="")
    status_lbl = ttk.Label(status_bar, text="", font=("Segoe UI", 10, "bold"))
    status_lbl.pack(side="left")
    STATUS_COLORS = {"on": "#2ecc71", "recording": "#e74c3c", "off": "#888888", "error": "#f1c40f"}

    def refresh_status():
        s = config.read_status()
        if not s or not winapi.is_process_alive(int(s.get("pid", 0))):
            color, text = "#888888", "ReplayBuffer isn't running: start it from the Start menu"
        else:
            color = STATUS_COLORS.get(s.get("state"), "#888888")
            text = s.get("text", "")
        dot.itemconfigure(dot_id, fill=color)
        status_lbl.configure(text=text)
        root.after(1000, refresh_status)

    refresh_status()

    v = {}
    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=10, pady=(10, 0))

    def tab(name):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text=name)
        f.columnconfigure(1, weight=1)
        return f

    def row(parent, r, label, widget, hint=None):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", pady=4, padx=(0, 10))
        widget.grid(row=r, column=1, sticky="we", pady=4)
        if hint:
            ttk.Label(parent, text=hint, foreground="#666").grid(row=r + 1, column=1, sticky="w")

    def combo(parent, key, choices, width=36):
        labels = [l for _, l in choices]
        var = tk.StringVar(value=dict(choices).get(cfg[key], labels[0]))
        cb = ttk.Combobox(parent, textvariable=var, values=labels, state="readonly", width=width)
        v[key] = ("choice", var, choices)
        return cb

    def check(parent, key, text):
        var = tk.BooleanVar(value=bool(cfg[key]))
        v[key] = ("bool", var)
        return ttk.Checkbutton(parent, text=text, variable=var)

    # ---------------------------------------------------------- Instant replay
    t = tab("Instant replay")
    buf_var = tk.StringVar(value=config.fmt_duration(cfg["buffer_seconds"]))
    buf = ttk.Combobox(t, textvariable=buf_var, values=[l for _, l in config.BUFFER_PRESETS], width=36)
    row(t, 0, "Save the last", buf, "Pick one, or type your own, like 45s, 3m or 1h30m.")
    est = ttk.Label(t, text="", foreground="#666")
    est.grid(row=2, column=1, sticky="w")

    ttk.Separator(t).grid(row=3, column=0, columnspan=2, sticky="we", pady=8)
    mons = winapi.list_monitors()
    mon_choices = [(m["device"], winapi.monitor_label(m)) for m in mons] or [("", "Primary screen")]
    if not cfg["monitor_device"]:
        prim = next((m for m in mons if m["primary"]), None)
        cfg["monitor_device"] = prim["device"] if prim else ""
    row(t, 4, "Capture", combo(t, "capture_mode", MODE_CHOICES, 52))
    row(t, 5, "Screen", combo(t, "monitor_device", mon_choices, 52))
    check(t, "only_when_game_running", "Only capture while a game is running (screen, sound and mic)"
          ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
    ttk.Label(t, foreground="#666", wraplength=520, justify="left",
              text="Nothing is recorded until a game starts. To capture the desktop anyway, press the "
                   "instant replay on/off hotkey (Alt+Shift+F10 by default) or use the tray menu, and "
                   "press it again to stop. Alt+F9 also records the desktop on demand."
              ).grid(row=7, column=0, columnspan=2, sticky="w", padx=(22, 0), pady=(0, 4))
    check(t, "start_with_windows", "Start with Windows (instant replay is on as soon as you log in)"
          ).grid(row=8, column=0, columnspan=2, sticky="w", pady=4)

    # ---------------------------------------------------------- Video
    t = tab("Video")
    fps_var = tk.StringVar(value=str(cfg["fps"]))
    v["fps"] = ("int", fps_var)
    row(t, 0, "Frame rate", ttk.Combobox(t, textvariable=fps_var, values=["30", "60", "120", "144"],
                                         state="readonly", width=36))
    row(t, 1, "Resolution", combo(t, "resolution", RES_CHOICES))
    row(t, 2, "Quality", combo(t, "quality", QUALITY_CHOICES))
    row(t, 3, "Encoder", combo(t, "encoder", list(ENCODER_LABELS.items())),
        )
    row(t, 4, "Format", combo(t, "codec", CODEC_CHOICES),
        "Encoding runs on your graphics card, so it barely touches game FPS.")
    check(t, "draw_mouse", "Show the mouse cursor").grid(row=6, column=0, columnspan=2, sticky="w", pady=4)

    # ---------------------------------------------------------- Audio
    t = tab("Audio")
    check(t, "record_system_audio", "Record game and system sound").grid(row=0, column=0, columnspan=2,
                                                                          sticky="w", pady=4)
    check(t, "record_mic", "Record my microphone").grid(row=1, column=0, columnspan=2, sticky="w", pady=4)
    try:
        from . import audio
        mics = audio.list_microphones()
    except Exception:
        mics = []
    mic_choices = [("", "Windows default microphone")] + [(m, m) for m in mics]
    row(t, 2, "Microphone", combo(t, "mic_device", mic_choices, 52))
    mic_vol = tk.DoubleVar(value=float(cfg["mic_volume"]) * 100)
    v["mic_volume"] = ("pct", mic_vol)
    vol_frame = ttk.Frame(t)
    vol_lbl = ttk.Label(vol_frame, width=5)
    ttk.Scale(vol_frame, from_=0, to=300, variable=mic_vol, length=300,
              command=lambda _=None: vol_lbl.config(text=f"{mic_vol.get():.0f}%")).pack(side="left")
    vol_lbl.pack(side="left", padx=6)
    vol_lbl.config(text=f"{mic_vol.get():.0f}%")
    row(t, 3, "Mic volume", vol_frame)
    check(t, "separate_audio_tracks",
          "Also keep game and mic on their own audio tracks (easier editing later)"
          ).grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
    off_var = tk.StringVar(value=str(cfg["audio_offset_ms"]))
    v["audio_offset_ms"] = ("int", off_var)
    row(t, 5, "Audio delay (ms)", ttk.Spinbox(t, from_=-1000, to=1000, increment=10,
                                              textvariable=off_var, width=10),
        "Only change this if sound and picture are out of sync. Positive values delay the audio.")

    # ---------------------------------------------------------- Hotkeys
    t = tab("Hotkeys")
    for r, (key, label) in enumerate([("hotkey_save", "Save replay"),
                                      ("hotkey_record", "Start/stop recording"),
                                      ("hotkey_toggle_buffer", "Instant replay on/off, or desktop capture in game-only mode")]):
        var = tk.StringVar(value=cfg[key])
        v[key] = ("hotkey", var)
        e = ttk.Entry(t, textvariable=var, width=30)
        _make_capture(e, var)
        row(t, r, label, e)
    ttk.Label(t, foreground="#666", text="Click a box and press the key combination you want.\n"
              "Use at least one of Ctrl, Alt or Shift so it doesn't fire while you type."
              ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(10, 0))

    # ---------------------------------------------------------- Storage & games
    t = tab("Storage & games")
    for r, (key, label) in enumerate([("output_dir", "Save clips to"),
                                      ("buffer_dir", "Buffer folder")]):
        var = tk.StringVar(value=cfg[key])
        v[key] = ("str", var)
        f = ttk.Frame(t)
        ttk.Entry(f, textvariable=var, width=48).pack(side="left", fill="x", expand=True)
        ttk.Button(f, text="Browse…", command=lambda var=var: _browse(var)).pack(side="left", padx=4)
        row(t, r * 2, label, f, None if key == "output_dir" else
            "Put this on a fast SSD with room for the whole replay length.")
    for r, (key, label, hint) in enumerate([
            ("extra_games", "Always a game", "Program names, comma separated, e.g. minecraft.exe, javaw.exe"),
            ("ignored_apps", "Never a game", "Program names to ignore, e.g. photoshop.exe")]):
        var = tk.StringVar(value=", ".join(cfg[key]))
        v[key] = ("list", var)
        row(t, 4 + r * 2, label, ttk.Entry(t, textvariable=var, width=48), hint)
    check(t, "notify_on_save", "Show a message when a clip is saved").grid(row=9, column=0,
                                                                          columnspan=2, sticky="w", pady=(8, 0))
    check(t, "osd_enabled", "Show on-screen messages over games (replay saved, replay off, settings changed…)"
          ).grid(row=10, column=0, columnspan=2, sticky="w", pady=(4, 0))
    row(t, 11, "Message position", combo(t, "osd_position", [
        ("top-right", "Top right"), ("top-left", "Top left"),
        ("bottom-right", "Bottom right"), ("bottom-left", "Bottom left")]))

    # ---------------------------------------------------------- estimate
    def update_estimate(*_):
        try:
            secs = config.parse_duration(buf_var.get())
        except ValueError:
            est.config(text="Type a length like 30s, 5m or 1h.")
            return
        tmp = dict(cfg, buffer_seconds=secs)
        try:
            tmp["fps"] = int(fps_var.get())
        except ValueError:
            pass
        q = v["quality"]
        tmp["quality"] = next(k for k, l in q[2] if l == q[1].get())
        w, h = 1920, 1080
        m = next((m for m in mons if m["primary"]), None)
        if m:
            w, h = m["w"], m["h"]
        gb = config.estimate_buffer_gb(tmp, w, h)
        free = winapi.free_disk_gb(v["buffer_dir"][1].get())
        free_txt = f", {free:.0f} GB free on that drive" if free else ""
        est.config(text=f"Uses about {gb:.1f} GB of disk space for the buffer{free_txt}.")

    buf_var.trace_add("write", update_estimate)
    fps_var.trace_add("write", update_estimate)
    v["quality"][1].trace_add("write", update_estimate)
    update_estimate()

    # ---------------------------------------------------------- buttons
    def collect():
        new = dict(cfg)
        new["buffer_seconds"] = config.parse_duration(buf_var.get())
        if new["buffer_seconds"] < 5 or new["buffer_seconds"] > 6 * 3600:
            raise ValueError("Replay length must be between 5 seconds and 6 hours.")
        for key, spec in v.items():
            kind, var = spec[0], spec[1]
            if kind == "choice":
                new[key] = next(k for k, l in spec[2] if l == var.get())
            elif kind == "bool":
                new[key] = bool(var.get())
            elif kind == "int":
                new[key] = int(var.get())
            elif kind == "pct":
                new[key] = round(var.get() / 100, 2)
            elif kind == "list":
                new[key] = [s.strip() for s in var.get().split(",") if s.strip()]
            elif kind == "hotkey":
                val = var.get().strip().lower()
                if val:
                    hotkeys.parse(val)
                new[key] = val
            else:
                new[key] = var.get().strip()
        keys = [new["hotkey_save"], new["hotkey_record"], new["hotkey_toggle_buffer"]]
        if len({k for k in keys if k}) != len([k for k in keys if k]):
            raise ValueError("Two actions share the same hotkey.")
        return new

    def save(close=True):
        try:
            new = collect()
        except ValueError as e:
            messagebox.showerror("ReplayBuffer", str(e), parent=root)
            return
        config.save(new)
        autostart.set_enabled(new["start_with_windows"])
        cfg.update(new)
        if close:
            root.destroy()

    bar = ttk.Frame(root, padding=10)
    bar.pack(fill="x")
    ttk.Button(bar, text="Open clips folder",
               command=lambda: (os.makedirs(v["output_dir"][1].get(), exist_ok=True),
                                os.startfile(v["output_dir"][1].get()))).pack(side="left")
    ttk.Button(bar, text="Open log",
               command=lambda: os.path.exists(config.LOG_PATH) and os.startfile(config.LOG_PATH)
               ).pack(side="left", padx=6)
    ttk.Button(bar, text="Cancel", command=root.destroy).pack(side="right")
    ttk.Button(bar, text="Apply", command=lambda: save(False)).pack(side="right", padx=6)
    ttk.Button(bar, text="Save", command=save).pack(side="right")
    root.mainloop()


def _browse(var):
    d = filedialog.askdirectory(initialdir=var.get() or os.path.expanduser("~"))
    if d:
        var.set(os.path.normpath(d))


_TK_KEYS = {"Return": "enter", "Prior": "pageup", "Next": "pagedown", "Print": "printscreen",
            "Scroll_Lock": "scrolllock", "minus": "-", "equal": "=", "bracketleft": "[",
            "bracketright": "]", "semicolon": ";", "apostrophe": "'", "comma": ",", "period": ".",
            "slash": "/", "grave": "`", "backslash": "\\"}
_MODIFIER_KEYS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Win_L", "Win_R",
                  "Meta_L", "Meta_R"}


def _make_capture(entry, var):
    def on_key(ev):
        if ev.keysym in _MODIFIER_KEYS:
            return "break"
        if ev.keysym in ("BackSpace", "Delete", "Escape") and not ev.state & 0x2000D:
            var.set("" if ev.keysym != "Escape" else var.get())
            return "break"
        mods = []
        if ev.state & 0x4:
            mods.append("ctrl")
        if ev.state & 0x20000:  # Alt on Windows
            mods.append("alt")
        if ev.state & 0x1:
            mods.append("shift")
        key = _TK_KEYS.get(ev.keysym, ev.keysym.lower())
        if key.startswith("kp_") and key[3:].isdigit():
            key = "num" + key[3:]
        combo = "+".join(mods + [key])
        try:
            hotkeys.parse(combo)
            var.set(combo)
        except ValueError:
            pass
        return "break"

    entry.bind("<KeyPress>", on_key)

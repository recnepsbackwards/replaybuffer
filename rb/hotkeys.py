"""Global hotkeys through RegisterHotKey, so they work while a game has focus."""
import ctypes
import logging
import threading
from ctypes import wintypes

log = logging.getLogger("hotkeys")
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

VK = {f"f{i}": 0x6F + i for i in range(1, 25)}
VK.update({chr(c): c for c in range(ord("0"), ord("9") + 1)})
VK.update({chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)})
VK.update({"space": 0x20, "enter": 0x0D, "tab": 0x09, "home": 0x24, "end": 0x23,
           "insert": 0x2D, "delete": 0x2E, "pageup": 0x21, "pagedown": 0x22,
           "printscreen": 0x2C, "pause": 0x13, "scrolllock": 0x91,
           "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
           "num0": 0x60, "num1": 0x61, "num2": 0x62, "num3": 0x63, "num4": 0x64,
           "num5": 0x65, "num6": 0x66, "num7": 0x67, "num8": 0x68, "num9": 0x69,
           "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
           ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0, "\\": 0xDC})


def parse(combo):
    """'alt+shift+f10' -> (modifiers, vk). Raises ValueError if invalid."""
    parts = [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    mods = 0
    for p in parts[:-1]:
        if p not in MODS:
            raise ValueError(f"unknown modifier '{p}'")
        mods |= MODS[p]
    key = parts[-1]
    if key not in VK:
        raise ValueError(f"unknown key '{key}'")
    return mods, VK[key]


def pretty(combo):
    return "+".join(p.capitalize() if len(p) > 1 else p.upper() for p in combo.split("+"))


class HotkeyManager:
    """Owns a thread with a message loop. set(bindings) re-registers them."""

    def __init__(self, on_error=None):
        self.on_error = on_error or (lambda msg: None)
        self._thread = None
        self._tid = None

    def set(self, bindings):
        """bindings: dict combo -> callback"""
        self.stop()
        ready = threading.Event()
        self._thread = threading.Thread(target=self._loop, args=(bindings, ready), daemon=True,
                                        name="hotkeys")
        self._thread.start()
        ready.wait(3)

    def _loop(self, bindings, ready):
        self._tid = kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create the queue
        callbacks = {}
        failed = []
        for i, (combo, cb) in enumerate(bindings.items(), start=1):
            if not combo:
                continue
            try:
                mods, vk = parse(combo)
            except ValueError as e:
                failed.append(f"{combo} ({e})")
                continue
            if user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                callbacks[i] = cb
            else:
                failed.append(f"{pretty(combo)} (already used by another app)")
        ready.set()
        if failed:
            log.warning("hotkeys failed: %s", failed)
            self.on_error("Couldn't register hotkey: " + ", ".join(failed))
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in callbacks:
                try:
                    callbacks[msg.wParam]()
                except Exception:
                    log.exception("hotkey callback")
        for i in callbacks:
            user32.UnregisterHotKey(None, i)

    def stop(self):
        if self._thread and self._thread.is_alive() and self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(2)
        self._thread = None

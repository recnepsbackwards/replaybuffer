"""On-screen popup ("Replay saved", "Instant replay off", ...) drawn over games.

Windows notifications are hidden while a game is fullscreen, so this draws its
own small panel: a per-pixel-alpha layered window that is always on top,
click-through and never takes focus, so it can't interrupt the game."""
import ctypes
import logging
import os
import queue
import threading
import time
from ctypes import wintypes

from PIL import Image, ImageChops, ImageDraw, ImageFont

log = logging.getLogger("overlay")
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOPMOST = 0x80000, 0x20, 0x8
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
ULW_ALPHA, AC_SRC_ALPHA = 2, 1
PM_REMOVE = 1

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.GetDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p,
                                       wintypes.HDC, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                       wintypes.DWORD]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


# kind -> (accent colour, symbol)
STYLES = {
    "saved": ((46, 204, 113), "✓"),
    "saving": ((52, 152, 219), "↓"),
    "on": ((46, 204, 113), "●"),
    "off": ((149, 165, 166), "■"),
    "recording": ((231, 76, 60), "●"),
    "info": ((52, 152, 219), "i"),
    "game": ((155, 89, 182), "▶"),
    "warn": ((241, 196, 15), "!"),
    "error": ((231, 76, 60), "!"),
}

FONTS_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")


def _font(names, size):
    for n in names:
        try:
            return ImageFont.truetype(os.path.join(FONTS_DIR, n), size)
        except OSError:
            continue
    return ImageFont.load_default()


def render(kind, title, subtitle="", scale=1.0):
    """Draws the panel and returns a premultiplied-alpha RGBA image."""
    accent, symbol = STYLES.get(kind, STYLES["info"])
    s = scale
    f_title = _font(["segoeuib.ttf", "arialbd.ttf"], int(17 * s))
    f_sub = _font(["segoeui.ttf", "arial.ttf"], int(13 * s))
    f_sym = _font(["seguisym.ttf", "segoeuib.ttf"], int(20 * s))
    pad, icon = int(16 * s), int(38 * s)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    tw = probe.textlength(title, font=f_title)
    sw = probe.textlength(subtitle, font=f_sub) if subtitle else 0
    w = int(min(max(tw, sw) + pad * 3 + icon, 560 * s))
    h = int((70 if subtitle else 58) * s)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=int(12 * s), fill=(18, 20, 26, 235),
                        outline=(255, 255, 255, 40), width=1)
    d.rounded_rectangle((0, int(10 * s), int(4 * s), h - int(10 * s)), radius=int(2 * s), fill=accent + (255,))
    cy = h // 2
    ix = pad
    d.ellipse((ix, cy - icon // 2, ix + icon, cy + icon // 2), fill=accent + (255,))
    d.text((ix + icon / 2, cy), symbol, font=f_sym, fill=(255, 255, 255, 255), anchor="mm")
    tx = ix + icon + pad - int(4 * s)
    if subtitle:
        d.text((tx, cy - int(2 * s)), title, font=f_title, fill=(255, 255, 255, 255), anchor="ls")
        d.text((tx, cy + int(6 * s)), subtitle, font=f_sub, fill=(190, 195, 205, 255), anchor="lt")
    else:
        d.text((tx, cy), title, font=f_title, fill=(255, 255, 255, 255), anchor="lm")
    # premultiply for UpdateLayeredWindow
    r, g, b, a = img.split()
    r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
    return Image.merge("RGBA", (r, g, b, a))


class Overlay:
    """Call show(kind, title, subtitle, monitor) from any thread."""

    def __init__(self, get_cfg):
        self.get_cfg = get_cfg
        self._q = queue.Queue()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="overlay")
        self._thread.start()

    def show(self, kind, title, subtitle="", monitor=None, seconds=3.0):
        self._q.put((kind, title, subtitle, monitor, seconds))

    # ------------------------------------------------------------ window thread
    def _loop(self):
        try:
            self._create_window()
        except Exception:
            log.exception("overlay window failed")
            return
        msg = wintypes.MSG()
        shown_at = hide_at = 0.0
        visible = False
        while True:
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            try:
                item = self._q.get(timeout=0.016 if visible else 0.25)
            except queue.Empty:
                item = None
            if item:
                try:
                    self._prepare(*item[:4])
                    shown_at, hide_at = time.time(), time.time() + item[4]
                    if not visible:
                        user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
                        visible = True
                    user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
                except Exception:
                    log.exception("overlay draw")
            if visible:
                now = time.time()
                if now >= hide_at + 0.3:
                    user32.ShowWindow(self.hwnd, SW_HIDE)
                    visible = False
                    continue
                if now < shown_at + 0.12:
                    alpha = (now - shown_at) / 0.12
                elif now > hide_at:
                    alpha = 1 - (now - hide_at) / 0.3
                else:
                    alpha = 1.0
                self._blit(int(255 * max(0.0, min(1.0, alpha))))

    def _create_window(self):
        self._wndproc = WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l))
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = "ReplayBufferOverlay"
        user32.RegisterClassExW(ctypes.byref(wc))
        ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        self.hwnd = user32.CreateWindowExW(ex, "ReplayBufferOverlay", "ReplayBuffer", WS_POPUP,
                                           0, 0, 10, 10, None, None, hinst, None)
        if not self.hwnd:
            raise OSError(ctypes.get_last_error(), "CreateWindowEx failed")
        # keep the popup out of recordings and screenshots (Windows 10 2004+)
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        if not user32.SetWindowDisplayAffinity(self.hwnd, 0x11):  # WDA_EXCLUDEFROMCAPTURE
            log.warning("could not exclude overlay from capture (error %s)", ctypes.get_last_error())
        self._img = None

    def _prepare(self, kind, title, subtitle, monitor):
        from . import winapi
        mon = monitor or next((m for m in winapi.list_monitors() if m["primary"]), None) \
            or {"x": 0, "y": 0, "w": 1920, "h": 1080}
        scale = max(1.0, min(2.0, mon["h"] / 1080))
        img = render(kind, title, subtitle, scale)
        margin = int(28 * scale)
        pos = self.get_cfg().get("osd_position", "top-right")
        x = mon["x"] + margin if "left" in pos else mon["x"] + mon["w"] - img.width - margin
        y = mon["y"] + margin if "top" in pos else mon["y"] + mon["h"] - img.height - margin * 2
        self._img, self._pos = img, (x, y)

    def _blit(self, alpha):
        img = self._img
        if getattr(self, "_last", None) == (id(img), alpha):
            return  # nothing changed since the last frame
        self._last = (id(img), alpha)
        w, h = img.size
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmi = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w, biHeight=-h,
                               biPlanes=1, biBitCount=32, biCompression=0)
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(screen, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        data = img.tobytes("raw", "BGRA")
        ctypes.memmove(bits, data, len(data))
        old = gdi32.SelectObject(mem, hbmp)
        blend = BLENDFUNCTION(0, 0, alpha, AC_SRC_ALPHA)
        user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(POINT(*self._pos)), ctypes.byref(SIZE(w, h)),
                                   mem, ctypes.byref(POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)

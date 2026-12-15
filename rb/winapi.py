"""Small ctypes wrappers around the Win32 calls the app needs (no pywin32)."""
import ctypes
import os
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def set_dpi_aware():
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


# ---------------------------------------------------------------- monitors
class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                     ctypes.POINTER(RECT), wintypes.LPARAM)
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]


def _monitor_info(hmon):
    mi = MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return None
    r = mi.rcMonitor
    return {"device": mi.szDevice, "x": r.left, "y": r.top,
            "w": r.right - r.left, "h": r.bottom - r.top,
            "primary": bool(mi.dwFlags & 1)}


def list_monitors():
    mons = []

    def cb(hmon, hdc, rect, data):
        info = _monitor_info(hmon)
        if info:
            mons.append(info)
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    mons.sort(key=lambda m: (not m["primary"], m["x"], m["y"]))
    return mons


def monitor_label(m):
    num = m["device"].replace("\\\\.\\DISPLAY", "")
    tag = " (primary)" if m["primary"] else ""
    return f"Display {num}: {m['w']}x{m['h']}{tag}"


# ---------------------------------------------------------------- windows / processes
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def process_path(pid):
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(h)


def foreground_window():
    """Returns info about the focused window, or None."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, title, 512)
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    mon = _monitor_info(user32.MonitorFromWindow(hwnd, 2))  # MONITOR_DEFAULTTONEAREST
    return {"hwnd": hwnd, "pid": pid.value, "path": process_path(pid.value),
            "title": title.value, "class": cls.value,
            "rect": (r.left, r.top, r.right, r.bottom), "monitor": mon}


def is_process_alive(pid):
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(h)


# ---------------------------------------------------------------- single instance
def acquire_single_instance(name="Local\\ReplayBuffer_SingleInstance"):
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    h = kernel32.CreateMutexW(None, False, name)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return h


# ---------------------------------------------------------------- named pipes
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
kernel32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                               ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]


class NamedPipeServer:
    """One-shot outbound pipe that ffmpeg opens as a normal file."""

    def __init__(self, name, buffer_size=1 << 20):
        self.name = name
        self.handle = kernel32.CreateNamedPipeW(name, 0x2,  # PIPE_ACCESS_OUTBOUND
                                                0x0,        # PIPE_TYPE_BYTE | PIPE_WAIT
                                                1, buffer_size, 0, 0, None)
        if self.handle == INVALID_HANDLE_VALUE or not self.handle:
            raise OSError(ctypes.get_last_error(), f"CreateNamedPipe failed for {name}")

    def wait_for_client(self):
        ok = kernel32.ConnectNamedPipe(self.handle, None)
        return bool(ok) or ctypes.get_last_error() == 535  # ERROR_PIPE_CONNECTED

    def write(self, data):
        view = memoryview(data)
        while len(view):
            written = wintypes.DWORD()
            buf = (ctypes.c_char * len(view)).from_buffer_copy(view)
            if not kernel32.WriteFile(self.handle, buf, len(view), ctypes.byref(written), None):
                raise OSError(ctypes.get_last_error(), "pipe closed")
            view = view[written.value:]

    def unblock(self):
        """Connect to ourselves so a thread stuck in wait_for_client() returns."""
        h = kernel32.CreateFileW(self.name, 0x80000000, 0, None, 3, 0, None)  # GENERIC_READ, OPEN_EXISTING
        if h and h != INVALID_HANDLE_VALUE:
            kernel32.CloseHandle(h)

    def close(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


# ---------------------------------------------------------------- child process cleanup
class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_job = None


def kill_with_app(process_handle):
    """Ties a child process to this app: Windows ends it when the app exits,
    even if the app crashes or is killed, so ffmpeg never keeps running alone."""
    global _job
    if _job is None:
        job = kernel32.CreateJobObjectW(None, None)
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        _job = job
    return bool(kernel32.AssignProcessToJobObject(_job, int(process_handle)))


# ---------------------------------------------------------------- GPU priority
_gdi32 = ctypes.WinDLL("gdi32")
_set_gpu_prio = _gdi32.D3DKMTSetProcessSchedulingPriorityClass
_set_gpu_prio.argtypes = [wintypes.HANDLE, ctypes.c_int]
_set_gpu_prio.restype = ctypes.c_long
GPU_PRIORITY_NAMES = {5: "realtime", 4: "high"}


def raise_gpu_priority(process_handle, timeout=5.0):
    """Moves a process ahead of games in the GPU scheduler (what OBS does).
    Without it a game holding the GPU at 99% starves the screen grab and the
    clip stutters. The call only works once the process has set up its
    graphics, so it retries for a few seconds. Returns the class name or None."""
    deadline = time.monotonic() + timeout
    while True:
        for cls in (5, 4):
            if _set_gpu_prio(int(process_handle), cls) == 0:
                return GPU_PRIORITY_NAMES[cls]
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


# ---------------------------------------------------------------- misc
def free_disk_gb(path):
    free = ctypes.c_ulonglong()
    target = path
    while target and not os.path.exists(target):
        target = os.path.dirname(target)
    if not target:
        return None
    if kernel32.GetDiskFreeSpaceExW(ctypes.c_wchar_p(target), ctypes.byref(free), None, None):
        return free.value / 1e9
    return None

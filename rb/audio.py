"""Captures system audio (WASAPI loopback) and the microphone, and feeds each
into a named pipe that ffmpeg reads as raw PCM.

WASAPI loopback delivers nothing while the PC is silent, so the pump pads the
stream with silence against a wall clock to keep audio in sync with video."""
import collections
import logging
import threading
import time

from . import winapi

log = logging.getLogger("audio")

try:
    import pyaudiowpatch as pyaudio
except Exception:  # pragma: no cover
    pyaudio = None


def _pa():
    if pyaudio is None:
        raise RuntimeError("PyAudioWPatch is not installed")
    return pyaudio.PyAudio()


def list_microphones(ffmpeg=None):
    """Microphone names as ffmpeg's DirectShow input sees them.

    The microphone is recorded by ffmpeg itself (dshow), which works with
    headsets like wireless HyperX/SteelSeries that PortAudio's WASAPI path
    refuses to open."""
    import re
    import subprocess
    from .ffmpeg import NO_WINDOW, find_ffmpeg
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        return []
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                           capture_output=True, text=True, errors="replace", timeout=15,
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    except Exception:
        return []
    return re.findall(r'\]\s+"([^"]+)"\s+\(audio\)', r.stderr)


def default_microphone_name():
    """The Windows default recording device's name, or ''."""
    if pyaudio is None:
        return ""
    try:
        p = _pa()
        try:
            return p.get_default_wasapi_device(d_in=True)["name"]
        finally:
            p.terminate()
    except Exception:
        return ""


def resolve_microphone(wanted, ffmpeg=None):
    """Picks the dshow device for the configured mic ('' = Windows default)."""
    names = list_microphones(ffmpeg)
    if not names:
        return None
    want = wanted or default_microphone_name()
    if want in names:
        return want
    for n in names:  # dshow can truncate long names to 31 characters
        if want and (want.startswith(n) or n.startswith(want)):
            return n
    return names[0]


class AudioSource:
    def __init__(self, kind, device_name=""):
        self.kind = kind  # "system" or "mic"
        self.device_name = device_name
        self.rate = 48000
        self.channels = 2
        self.label = ""
        self._p = None
        self._stream = None
        self._q = collections.deque()
        self._lock = threading.Lock()

    def open(self):
        self._p = _pa()
        p = self._p
        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        if self.kind == "system":
            dev = p.get_default_wasapi_loopback()
        else:
            dev = None
            if self.device_name:
                for i in range(wasapi["deviceCount"]):
                    d = p.get_device_info_by_host_api_device_index(wasapi["index"], i)
                    if d["name"] == self.device_name and d["maxInputChannels"] > 0 \
                            and not d.get("isLoopbackDevice"):
                        dev = d
                        break
            if dev is None:
                dev = p.get_device_info_by_index(wasapi["defaultInputDevice"])
        self.rate = int(dev["defaultSampleRate"])
        self.channels = max(1, int(dev["maxInputChannels"]))
        if self.kind == "mic":
            self.channels = min(self.channels, 2)
        self.label = dev["name"]
        self._stream = p.open(format=pyaudio.paInt16, channels=self.channels, rate=self.rate,
                              input=True, input_device_index=dev["index"],
                              frames_per_buffer=int(self.rate / 100),
                              stream_callback=self._callback)
        self._stream.start_stream()
        log.info("%s audio: %s (%d Hz, %d ch)", self.kind, self.label, self.rate, self.channels)

    def _callback(self, data, frames, time_info, status):
        with self._lock:
            self._q.append(data)
            if len(self._q) > 2000:  # ~20s; nobody is reading
                self._q.popleft()
        return (None, pyaudio.paContinue)

    def drain(self):
        with self._lock:
            if not self._q:
                return b""
            data = b"".join(self._q)
            self._q.clear()
            return data

    def close(self):
        try:
            if self._stream:
                self._stream.stop_stream()
                self._stream.close()
        except Exception:
            pass
        try:
            if self._p:
                self._p.terminate()
        except Exception:
            pass
        self._stream = self._p = None


class PipePump(threading.Thread):
    """Writes one AudioSource into a named pipe at real-time pace."""

    def __init__(self, source, pipe_name):
        super().__init__(daemon=True, name=f"pump-{source.kind}")
        self.source = source
        self.pipe = winapi.NamedPipeServer(pipe_name)
        self.pipe_name = pipe_name
        self._stop = threading.Event()
        self.connected = threading.Event()

    def run(self):
        try:
            if not self.pipe.wait_for_client() or self._stop.is_set():
                return
            self.connected.set()
            src = self.source
            bpf = 2 * src.channels  # bytes per frame (s16)
            rate = src.rate
            src.drain()  # throw away anything captured before ffmpeg was ready
            t0 = time.perf_counter()
            written = 0
            while not self._stop.is_set():
                time.sleep(0.01)
                data = src.drain()
                target = int((time.perf_counter() - t0) * rate)
                if data:
                    frames = len(data) // bpf
                    if written + frames > target + rate * 0.3:
                        # device clock running fast: drop the excess to stay in sync
                        keep = max(0, int(target + rate * 0.05 - written))
                        data = data[:keep * bpf]
                        frames = keep
                    if frames:
                        self.pipe.write(data[:frames * bpf])
                        written += frames
                lag = target - written
                if lag > rate * 0.1:  # silence from loopback (or a hiccup): pad
                    pad = lag - int(rate * 0.04)
                    self.pipe.write(bytes(pad * bpf))
                    written += pad
        except OSError:
            pass  # ffmpeg closed the pipe
        except Exception:
            log.exception("audio pump failed")
        finally:
            self.pipe.close()

    def stop(self):
        self._stop.set()
        if not self.connected.is_set():
            self.pipe.unblock()

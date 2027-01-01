"""System sound (WASAPI loopback, or a virtual loopback device on macOS) as 16 kHz mono 16-bit chunks of 20 ms."""
import collections
import sys
import threading
import time

import numpy as np

RATE = 16000
CHUNK = 320                 # samples, 20 ms
MAX_CHUNKS = 5              # 100 ms; older sound is dropped, never queued


class Resampler:
    """Channel average, box low-pass over the decimation window, linear interpolation; keeps its phase."""

    def __init__(self, rate, channels):
        self.step = rate / RATE
        self.channels = channels
        self.width = max(1, int(round(self.step)))
        self.tail = np.zeros(self.width, np.float32)
        self.pos = 0.0

    def process(self, raw):
        x = np.frombuffer(raw, np.int16).reshape(-1, self.channels).astype(np.float32).mean(axis=1)
        x = np.concatenate([self.tail, x])
        total = np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])
        smooth = (total[self.width:] - total[:-self.width]) / self.width    # len(x) - width + 1
        usable = len(smooth) - 1
        count = max(0, int(np.ceil((usable - self.pos) / self.step)))
        at = self.pos + self.step * np.arange(count)
        out = np.interp(at, np.arange(len(smooth)), smooth)
        self.pos = self.pos + self.step * count - usable
        self.tail = x[len(x) - self.width:]
        return np.clip(np.rint(out), -32768, 32767).astype("<i2")


class Audio(threading.Thread):
    def __init__(self, on_chunk=lambda: None):
        super().__init__(daemon=True, name="audio")
        self.chunks = collections.deque(maxlen=MAX_CHUNKS)
        self.on_chunk = on_chunk
        self.wanted = threading.Event()
        self.stopping = False
        self.status = "off"
        self.last_data = 0.0

    def set_enabled(self, on):
        (self.wanted.set if on else self.wanted.clear)()
        if not on:
            self.chunks.clear()

    def stop(self):
        self.stopping = True
        self.wanted.set()

    def _sink(self, rate, channels):
        """Returns feed(int16 bytes), which fills self.chunks."""
        resampler, pending = Resampler(rate, channels), [np.zeros(0, "<i2")]

        def feed(data):
            samples = np.concatenate([pending[0], resampler.process(data)])
            while len(samples) >= CHUNK:
                self.chunks.append(samples[:CHUNK].tobytes())
                samples = samples[CHUNK:]
                self.on_chunk()
            pending[0] = samples
            self.last_data = time.monotonic()
        return feed

    def run(self):
        while not self.stopping:
            if not self.wanted.is_set():
                self.status = "off"
            self.wanted.wait()
            if self.stopping:
                return
            close = None
            try:
                self.status, active, close = open_source(self._sink)
                while self.wanted.is_set() and not self.stopping and active():
                    time.sleep(0.1)
            except Exception as error:                  # no output device: video goes on without sound
                self.status = f"no sound: {error}"
                time.sleep(3)
            finally:
                if close:
                    close()


# ---------------------------------------------------------------- sources
# Each opener returns (device name, is_active(), close()); sink(rate, channels) gives the function for the samples.

VIRTUAL_INPUTS = ("blackhole", "loopback", "soundflower", "vb-cable", "monitor of ")
NO_VIRTUAL_INPUT = "macOS cannot record its own output; install BlackHole 2ch and choose it in a Multi-Output Device"


def pick_virtual_input(devices):
    """[(name, input channels)] -> index of the first virtual loopback device. Never picks a microphone."""
    for index, (name, channels) in enumerate(devices):
        if channels > 0 and any(word in name.lower() for word in VIRTUAL_INPUTS):
            return index
    raise RuntimeError(NO_VIRTUAL_INPUT)


def open_wasapi(sink):
    try:
        import pyaudiowpatch as pa
    except ImportError:
        raise RuntimeError("PyAudioWPatch is not installed") from None
    api = pa.PyAudio()                                  # a new instance also sees a changed default device
    try:
        device = api.get_default_wasapi_loopback()
        stream = _open_pyaudio_stream(pa, api, device, sink)
    except Exception:
        api.terminate()
        raise
    return device["name"].replace(" [Loopback]", ""), stream.is_active, lambda: (stream.close(), api.terminate())


def _open_pyaudio_stream(pa, api, device, sink):
    rate, channels = int(device["defaultSampleRate"]), device["maxInputChannels"]
    feed = sink(rate, channels)

    def callback(data, _frames, _time, _flags):
        feed(data)
        return None, pa.paContinue

    return api.open(format=pa.paInt16, channels=channels, rate=rate, input=True, input_device_index=device["index"],
                    frames_per_buffer=rate // 100, stream_callback=callback)


def open_virtual_input(sink):
    """macOS and Linux: a loopback device through sounddevice, or PyAudio if that is what is installed."""
    try:
        import sounddevice as sd
    except (ImportError, OSError):
        sd = None
    if sd:
        devices = list(sd.query_devices())
        index = pick_virtual_input([(d["name"], d["max_input_channels"]) for d in devices])
        rate, channels = int(devices[index]["default_samplerate"]), min(devices[index]["max_input_channels"], 2)
        feed = sink(rate, channels)
        stream = sd.RawInputStream(device=index, samplerate=rate, channels=channels, dtype="int16",
                                   blocksize=rate // 100, callback=lambda data, *_: feed(bytes(data)))
        stream.start()
        return devices[index]["name"], lambda: stream.active, stream.close
    try:
        import pyaudio as pa
    except ImportError:
        raise RuntimeError("the Python package sounddevice is not installed") from None
    api = pa.PyAudio()
    try:
        devices = [api.get_device_info_by_index(i) for i in range(api.get_device_count())]
        device = devices[pick_virtual_input([(d["name"], d["maxInputChannels"]) for d in devices])]
        stream = _open_pyaudio_stream(pa, api, device, sink)
    except Exception:
        api.terminate()
        raise
    return device["name"], stream.is_active, lambda: (stream.close(), api.terminate())


open_source = open_wasapi if sys.platform == "win32" else open_virtual_input

"""Screen capture (dxcam or mss/Quartz) reduced and sharpened for PSP 480x272 BGRA."""
import sys
import threading
import time

import cv2
import numpy as np

from jpeg_rate import HEIGHT, WIDTH

if sys.platform == "win32":
    from desktop_win32 import _rect, capture_hint, cursor_position, monitors, set_dpi_aware, window_rect, windows
    grab_nominal = None
else:
    from desktop_posix import capture_hint, cursor_position, grab_nominal, monitors, set_dpi_aware, window_rect, windows


def source_rect(source):
    """'monitor:0' or 'window:<hwnd>' -> desktop rectangle, or None if it is not available."""
    kind, _, number = source.partition(":")
    if kind == "window":
        return window_rect(int(number))
    rects = monitors()
    index = int(number)
    return rects[index] if index < len(rects) else None


def fit(width, height):
    """Largest centred box inside 480x272 with the aspect ratio of the source (16:9 fills it)."""
    if abs(width / height - WIDTH / HEIGHT) < 0.03:
        return 0, 0, WIDTH, HEIGHT
    scale = min(WIDTH / width, HEIGHT / height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    return (WIDTH - w) // 2, (HEIGHT - h) // 2, w, h


def resize_for_psp(image, w, h, dst):
    """Two-stage downscale + micro-contrast unsharp filter tuned for the PSP's 480x272 LCD."""
    ih, iw = image.shape[:2]
    src = image
    # Pre-decimate ultra-high-DPI sources (> 3x target) via fast hardware-friendly 2x box step
    if iw >= w * 3 and ih >= h * 3:
        src = cv2.resize(src, (w * 2, h * 2), interpolation=cv2.INTER_LINEAR)
    cv2.resize(src, (w, h), dst=dst, interpolation=cv2.INTER_AREA)
    # Enhance subpixel edge legibility (UI text, subtitles, pixel art) at 480x272
    blurred = cv2.GaussianBlur(dst, (0, 0), 0.82)
    dst[:] = cv2.addWeighted(dst, 1.22, blurred, -0.22, 0)
    dst[:, :, 3] = 255


class MssBackend:
    name = "mss"

    def __init__(self):
        import mss
        self.mss = mss.MSS()

    def grab(self, rect):
        if grab_nominal is not None:
            fast = grab_nominal(rect)
            if fast is not None:
                return fast, rect
        left, top, right, bottom = rect
        shot = self.mss.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
        return np.frombuffer(shot.raw, np.uint8).reshape(shot.height, shot.width, 4), rect

    def close(self):
        self.mss.close()


def _fix_dxcam_double_release():
    """dxcam 0.3.0 calls Release() itself and comtypes calls it again when the pointer is freed."""
    from dxcam.core.dxgi_duplicator import DXGIDuplicator
    from dxcam.core.stagesurf import StageSurface
    for cls, field in ((DXGIDuplicator, "duplicator"), (StageSurface, "texture")):
        original = cls.release
        if getattr(original, "balanced", False):
            continue

        def release(self, original=original, field=field):
            pointer = getattr(self, field, None)
            if pointer is not None:
                pointer.AddRef()
            original(self)

        release.balanced = True
        cls.release = release


class DxcamBackend:
    """Desktop Duplication. grab() returns None while the screen does not change."""
    name = "dxcam"

    def __init__(self):
        import dxcam
        _fix_dxcam_double_release()
        self.dxcam = dxcam
        self.camera = self.key = None

    def _open(self, monitor):
        self.close()
        factory = getattr(self.dxcam, "__factory", None)
        if factory is None:
            raise RuntimeError("unexpected dxcam version")
        for device, outputs in enumerate(factory.outputs):
            for index, output in enumerate(outputs):
                output.update_desc()
                r = output.desc.DesktopCoordinates
                if _rect(r) == monitor:
                    self.camera = self.dxcam.create(device_idx=device, output_idx=index, output_color="BGRA")
                    self.key = monitor
                    return
        raise RuntimeError("this monitor is not available through Desktop Duplication")

    def grab(self, rect):
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        for monitor in monitors():
            if monitor[0] <= cx < monitor[2] and monitor[1] <= cy < monitor[3]:
                break
        else:
            return None
        if monitor != self.key:
            self._open(monitor)
        left, top = max(rect[0], monitor[0]), max(rect[1], monitor[1])
        right, bottom = min(rect[2], monitor[2]), min(rect[3], monitor[3])
        region = (left - monitor[0], top - monitor[1], right - monitor[0], bottom - monitor[1])
        frame = self.camera.grab(region=region, copy=False)
        return None if frame is None else (frame, (left, top, right, bottom))

    def close(self):
        if self.camera is not None:
            self.camera.release()
        self.camera = self.key = None


BACKENDS = {"dxcam": DxcamBackend, "mss": MssBackend} if sys.platform == "win32" else {"mss": MssBackend}
DEFAULT_BACKEND = next(iter(BACKENDS))
_ARROW = np.array([[0, 0], [0, 11], [3, 8], [5, 12], [7, 11], [5, 7], [8, 7]], np.int32)


def draw_cursor(small, rect, box):
    """Desktop Duplication frames have no pointer, so draw one that is readable at 480x272."""
    point = cursor_position()
    if point is None:
        return None
    x, y = point[0] - rect[0], point[1] - rect[1]
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    if not (0 <= x < w and 0 <= y < h):
        return None
    pos = (box[0] + x * box[2] // w, box[1] + y * box[3] // h)
    if small is not None:
        shape = _ARROW + np.array(pos, np.int32)
        cv2.fillPoly(small, [shape], (255, 255, 255, 255), cv2.LINE_AA)
        cv2.polylines(small, [shape], True, (0, 0, 0, 255), 1, cv2.LINE_AA)
    return pos


class Capture(threading.Thread):
    """Grabs at the target rate while active; self.frame is (id, 480x272 BGRA array) or None."""

    def __init__(self, get_options):
        super().__init__(daemon=True, name="capture")
        self.get_options = get_options          # -> (source, backend name, fps, show cursor)
        self.active = threading.Event()
        self.stopping = False
        self.ready = threading.Condition()
        self.frame = None
        self.frame_id = 0
        self.status = "idle"
        self.fps = 0.0
        self.grab_ms = 0.0

    def stop(self):
        self.stopping = True
        self.active.set()

    def pause(self):
        self.active.clear()

    def resume(self):
        with self.ready:
            self.frame = None
        self.active.set()

    def _publish(self, image):
        with self.ready:
            self.frame_id += 1
            self.frame = (self.frame_id, image)
            self.ready.notify_all()

    def run(self):
        backend = base = rect = box = pointer = last_options = None
        failures, retry_at, captured, window_start = 0, 0.0, 0, time.perf_counter()
        next_at, hint = time.perf_counter(), ""
        while not self.stopping:
            if not self.active.is_set():
                if backend:
                    backend.close()
                backend = base = last_options = None
                self.status, self.fps = "idle", 0.0
                self.active.wait()
                failures, next_at = 0, time.perf_counter()
                continue
            source, wanted, fps, show_cursor = self.get_options()
            started = time.perf_counter()
            if (source, wanted) != last_options:
                if backend:
                    backend.close()
                backend, base, failures, last_options = None, None, 0, (source, wanted)
            try:
                target = source_rect(source)
                if target is None:
                    self.status = "source not available"
                    if base is not None or self.frame is None:
                        base = None
                        self._publish(np.zeros((HEIGHT, WIDTH, 4), np.uint8))
                    time.sleep(0.2)
                    continue
                if backend is None:
                    name = wanted
                    if failures >= 3 and wanted == "dxcam":
                        name, retry_at = "mss", started + 20
                    backend = BACKENDS[name]()
                elif backend.name != wanted and started > retry_at:
                    backend.close()
                    backend, failures = None, 2
                    continue
                grabbed = backend.grab(target)
                if grabbed:
                    image, rect = grabbed
                    box = fit(image.shape[1], image.shape[0])
                    base = np.zeros((HEIGHT, WIDTH, 4), np.uint8)
                    x, y, w, h = box
                    resize_for_psp(image, w, h, base[y:y + h, x:x + w])
                    hint = capture_hint(not base[y:y + h, x:x + w, :3].any())
                    captured += 1
                    self.grab_ms += 0.15 * ((time.perf_counter() - started) * 1e3 - self.grab_ms)
                if base is not None:
                    now_pointer = draw_cursor(None, rect, box) if show_cursor else None
                    if grabbed or now_pointer != pointer:
                        pointer, small = now_pointer, base.copy()
                        if show_cursor:
                            draw_cursor(small, rect, box)
                        self._publish(small)
                    failures = 0 if backend.name == wanted else failures
                self.status = f"{backend.name}, {target[2] - target[0]}x{target[3] - target[1]}"
                if backend.name != wanted:
                    self.status += f" ({wanted} failed)"
                self.status += hint
            except Exception as error:
                self.status = f"capture error: {error}{capture_hint(True)}"
                failures += 1
                try:
                    if backend:
                        backend.close()
                except Exception:
                    pass
                backend = None
                time.sleep(0.2)
            now = time.perf_counter()
            if now - window_start >= 1:
                self.fps, captured, window_start = captured / (now - window_start), 0, now
            next_at = max(next_at + 1 / fps, now)
            time.sleep(max(0.0, next_at - now))
        if backend:
            backend.close()

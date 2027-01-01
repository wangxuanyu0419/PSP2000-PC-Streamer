"""macOS (and Linux) side of the capture: monitors, windows, pointer position, permissions.

Coordinates are global points with the origin in the upper left corner of the main display, as in mss.
Quartz (pyobjc) is optional: without it there is no window list and no drawn pointer, but the picture works.
"""
import ctypes
import sys
import threading
import time

import numpy as np

MONITOR_CACHE = 2.0         # seconds; the capture loop asks for the monitors on every frame
SCREEN_HELP = ("allow your terminal in System Settings > Privacy & Security > Screen Recording, "
               "then quit and reopen the terminal")
_lock = threading.Lock()
_monitors = (0.0, [])

try:
    import Quartz
except ImportError:
    Quartz = None


def _core_graphics(name):
    """Result of a CoreGraphics permission function; None if it does not exist here."""
    if sys.platform != "darwin":
        return None
    try:
        function = getattr(ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"), name)
        function.restype, function.argtypes = ctypes.c_bool, []
        return function()
    except (OSError, AttributeError):       # macOS older than 11
        return None


def set_dpi_aware():
    """Same entry point as on Windows. There is no DPI switch here; macOS shows its permission prompt once."""
    if _core_graphics("CGPreflightScreenCaptureAccess") is False:
        _core_graphics("CGRequestScreenCaptureAccess")
        print(f"  Screen Recording is not allowed yet: {SCREEN_HELP}.", flush=True)


def capture_hint(black):
    """Without the permission macOS delivers a black picture or only the wallpaper, and no error."""
    if sys.platform != "darwin":
        return ""
    allowed = _core_graphics("CGPreflightScreenCaptureAccess")
    if allowed is False or black:
        return f" - no Screen Recording permission: {SCREEN_HELP}"
    return ""


def grab_nominal(rect):
    """Fast 1x nominal-resolution capture on macOS Retina displays (~4-5x faster than 2x Retina mss for 480x272)."""
    if sys.platform != "darwin" or Quartz is None:
        return None
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        return None
    opts = getattr(Quartz, "kCGWindowImageNominalResolution", 16) | getattr(Quartz, "kCGWindowImageBoundsIgnoreFraming", 1)
    img = Quartz.CGWindowListCreateImage(
        ((left, top), (w, h)),
        Quartz.kCGWindowListOptionOnScreenOnly,
        Quartz.kCGNullWindowID,
        opts,
    )
    if img is None:
        return None
    iw = Quartz.CGImageGetWidth(img)
    ih = Quartz.CGImageGetHeight(img)
    bpr = Quartz.CGImageGetBytesPerRow(img)
    if iw <= 0 or ih <= 0 or bpr < iw * 4:
        return None
    provider = Quartz.CGImageGetDataProvider(img)
    data = Quartz.CGDataProviderCopyData(provider)
    if data is None:
        return None
    arr = np.frombuffer(data, dtype=np.uint8)
    if arr.size < ih * bpr:
        return None
    return arr[:ih * bpr].reshape((ih, bpr // 4, 4))[:, :iw, :]


def monitors():
    """[(left, top, right, bottom)], main display (origin 0, 0) first, then left to right."""
    global _monitors
    with _lock:
        read_at, rects = _monitors
        if not rects or time.monotonic() - read_at > MONITOR_CACHE:
            try:
                import mss
                with mss.MSS() as screen:
                    rects = [(m["left"], m["top"], m["left"] + m["width"], m["top"] + m["height"])
                             for m in screen.monitors[1:]]
            except Exception:               # no display at all, for example in an SSH session
                rects = []
            rects.sort(key=lambda r: (r[:2] != (0, 0), r))
            _monitors = time.monotonic(), rects
        return rects


def _bounds(info):
    b = info["kCGWindowBounds"]
    left, top = int(b["X"]), int(b["Y"])
    return left, top, left + int(b["Width"]), top + int(b["Height"])


def window_rect(number):
    """Bounds of a window that is on the screen, else None."""
    if Quartz is None:
        return None
    found = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, number) or ()
    return _bounds(found[0]) if found and found[0].get("kCGWindowIsOnscreen") else None


def windows():
    """[(window number, title)] of normal windows; titles need the Screen Recording permission."""
    if Quartz is None:
        return []
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    found = []
    for info in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or ():
        left, top, right, bottom = _bounds(info)
        if info.get("kCGWindowLayer", 0) == 0 and right - left > 200 and bottom - top > 150:
            title = " - ".join(t for t in (info.get("kCGWindowOwnerName"), info.get("kCGWindowName")) if t)
            found.append((int(info["kCGWindowNumber"]), title or "window"))
    return found


def cursor_position():
    if Quartz is None:
        return None
    point = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return int(point.x), int(point.y)

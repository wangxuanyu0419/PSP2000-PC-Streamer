"""Windows side of the capture: monitors, windows, pointer position, DPI (user32 and dwmapi)."""
import ctypes
import ctypes.wintypes as wt

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.IsWindow.argtypes = user32.IsIconic.argtypes = user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
ENUM_WINDOWS = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
ENUM_MONITORS = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)


class CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hCursor", wt.HANDLE), ("pt", wt.POINT)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]


def set_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        user32.SetProcessDPIAware()


def _rect(r):
    return r.left, r.top, r.right, r.bottom


def monitors():
    """[(left, top, right, bottom)], primary monitor first, then left to right."""
    found = []

    def cb(handle, _dc, _rc, _param):
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            found.append((not info.dwFlags & 1, _rect(info.rcMonitor)))
        return True

    user32.EnumDisplayMonitors(None, None, ENUM_MONITORS(cb), 0)
    return [rect for _secondary, rect in sorted(found)]


def window_rect(hwnd):
    """Visible bounds of a window, or None if it is closed, hidden or minimised."""
    if not user32.IsWindow(hwnd) or user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        return None
    r = wt.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:   # frame bounds
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return _rect(r)


def windows():
    """[(hwnd, title)] of normal visible top-level windows."""
    found = []

    def cb(hwnd, _):
        rect = window_rect(hwnd)
        cloaked = wt.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
        if rect and not cloaked.value and rect[2] - rect[0] > 200 and rect[3] - rect[1] > 150:
            title = ctypes.create_unicode_buffer(200)
            if user32.GetWindowTextW(hwnd, title, 200) and title.value != "Program Manager":
                found.append((int(hwnd), title.value))
        return True

    user32.EnumWindows(ENUM_WINDOWS(cb), 0)
    return found


def cursor_position():
    """(x, y) of the pointer on the desktop, or None while it is hidden."""
    info = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
    if not user32.GetCursorInfo(ctypes.byref(info)) or not info.flags & 1:
        return None
    return info.pt.x, info.pt.y


def capture_hint(_black):
    """Extra text for the capture status; Windows needs no permission."""
    return ""

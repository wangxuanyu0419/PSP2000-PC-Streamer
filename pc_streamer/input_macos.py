"""Keyboard and mouse events on macOS through Quartz (pyobjc-framework-Quartz) or pynput."""
import ctypes
import time

# macOS virtual key codes (physical positions of the ANSI layout), same names as input_map.SCAN.
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26,
    "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "enter": 36, "l": 37, "j": 38, "k": 40, "n": 45,
    "m": 46, "tab": 48, "space": 49, "backspace": 51, "esc": 53, "win": 55, "shift": 56, "alt": 58, "ctrl": 59,
    "f5": 96, "f6": 97, "f7": 98, "f3": 99, "f8": 100, "f9": 101, "f11": 103, "f10": 109, "f12": 111,
    "insert": 114, "home": 115, "pageup": 116, "delete": 117, "f4": 118, "end": 119, "f2": 120, "pagedown": 121,
    "f1": 122, "left": 123, "right": 124, "down": 125, "up": 126,
    "f24": 90,                              # macOS has no F24; F20 is the last one
}
CHORDS = {"browser_back": ("win", 33)}      # Command + [
FLAGS = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "win": 0x100000}
MOUSE_BUTTONS = {"mouse_left": 0, "mouse_right": 1, "mouse_middle": 2}
DOUBLE_CLICK, DOUBLE_CLICK_RADIUS = 0.45, 6
ACCESS_HELP = ("PSP buttons do nothing yet: allow your terminal in System Settings > Privacy & Security > "
               "Accessibility")


def accessibility_allowed():
    path = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
    try:
        function = ctypes.CDLL(path).AXIsProcessTrusted
        function.restype, function.argtypes = ctypes.c_bool, []
        return function()
    except (OSError, AttributeError):
        return True


class QuartzBackend:
    name = "Quartz"
    blocked = 0

    def __init__(self, quartz=None, allowed=accessibility_allowed):
        if quartz is None:
            import Quartz as quartz
        self.q, self.allowed = quartz, allowed
        self.keys, self.buttons = set(), []
        self.point, self.moved_at = (0.0, 0.0), 0.0
        self.click = (None, 0.0, (0.0, 0.0), 0)         # button, time, place, click count
        if not allowed() and hasattr(quartz, "CGRequestPostEventAccess"):
            quartz.CGRequestPostEventAccess()           # macOS shows its own prompt once

    @property
    def note(self):
        return "" if self.allowed() else ACCESS_HELP

    def _post(self, event):
        self.q.CGEventPost(self.q.kCGHIDEventTap, event)

    def _key(self, code, down, extra=0, repeat=False):
        q = self.q
        event = q.CGEventCreateKeyboardEvent(None, code, down)
        flags = q.CGEventGetFlags(event) | extra
        for name in self.keys & FLAGS.keys():
            flags |= FLAGS[name]
        q.CGEventSetFlags(event, flags)
        if repeat:
            q.CGEventSetIntegerValueField(event, q.kCGKeyboardEventAutorepeat, 1)
        self._post(event)

    def press(self, action, down):
        if action in MOUSE_BUTTONS:
            return self._button(action, down)
        if action in CHORDS:
            modifier, code = CHORDS[action]
            return self._key(code, down, FLAGS[modifier])
        repeat = down and action in self.keys
        (self.keys.add if down else self.keys.discard)(action)
        self._key(KEYCODES[action], down, repeat=repeat)

    def _location(self):
        """Posted moves arrive a little later, so continue from our own position during a movement."""
        if time.monotonic() - self.moved_at > 0.1:
            point = self.q.CGEventGetLocation(self.q.CGEventCreate(None))
            self.point = point.x, point.y
        return self.point

    def _button(self, action, down):
        q, number, now, (x, y) = self.q, MOUSE_BUTTONS[action], time.monotonic(), self._location()
        if down:
            last, at, (cx, cy), count = self.click
            near = abs(x - cx) <= DOUBLE_CLICK_RADIUS and abs(y - cy) <= DOUBLE_CLICK_RADIUS
            count = count + 1 if last == number and near and now - at < DOUBLE_CLICK else 1
            self.click = number, now, (x, y), count
            self.buttons.append(number)
        elif number in self.buttons:
            self.buttons.remove(number)
        kinds = ((q.kCGEventLeftMouseUp, q.kCGEventLeftMouseDown), (q.kCGEventRightMouseUp, q.kCGEventRightMouseDown),
                 (q.kCGEventOtherMouseUp, q.kCGEventOtherMouseDown))
        event = q.CGEventCreateMouseEvent(None, kinds[number][down], (x, y), number)
        q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, self.click[3])
        self._post(event)

    def move(self, dx, dy):
        from desktop_posix import monitors
        q, (x, y) = self.q, self._location()
        x, y = x + dx, y + dy
        rects = monitors()
        if rects and not any(l <= x < r and t <= y < b for l, t, r, b in rects):    # stay on the current display
            ox, oy = self.point
            l, t, r, b = next((m for m in rects if m[0] <= ox < m[2] and m[1] <= oy < m[3]), rects[0])
            x, y = min(max(x, l), r - 1), min(max(y, t), b - 1)
        self.point, self.moved_at = (x, y), time.monotonic()
        number = self.buttons[-1] if self.buttons else 0
        kind = ((q.kCGEventLeftMouseDragged, q.kCGEventRightMouseDragged, q.kCGEventOtherMouseDragged)[number]
                if self.buttons else q.kCGEventMouseMoved)
        event = q.CGEventCreateMouseEvent(None, kind, (x, y), number)
        q.CGEventSetIntegerValueField(event, q.kCGMouseEventDeltaX, dx)     # games with mouse look read these
        q.CGEventSetIntegerValueField(event, q.kCGMouseEventDeltaY, dy)
        self._post(event)

    def wheel(self, amount):
        lines = amount // 40                                                # one notch = 3 lines
        self._post(self.q.CGEventCreateScrollWheelEvent(None, self.q.kCGScrollEventUnitLine, 1, lines))


class PynputBackend:
    """Fallback, also usable under Linux/X11."""
    name = "pynput"
    blocked, note = 0, ""
    NAMES = {"win": "cmd", "pageup": "page_up", "pagedown": "page_down"}

    def __init__(self):
        from pynput import keyboard, mouse
        self.K, self.B = keyboard.Key, mouse.Button
        self.keyboard, self.mouse = keyboard.Controller(), mouse.Controller()

    def press(self, action, down):
        if action in MOUSE_BUTTONS:
            button = getattr(self.B, action[6:])
            return self.mouse.press(button) if down else self.mouse.release(button)
        key = action if len(action) == 1 else getattr(self.K, self.NAMES.get(action, action), None)
        if key is not None:
            (self.keyboard.press if down else self.keyboard.release)(key)

    def move(self, dx, dy):
        self.mouse.move(dx, dy)

    def wheel(self, amount):
        self.mouse.scroll(0, amount // 120)

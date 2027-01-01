"""PSP pad state -> keyboard and mouse events (SendInput, Quartz on macOS), or an Xbox 360 pad if ViGEmBus exists.

Mapper holds all state logic and talks to a small backend, so it is tested without real input.
"""
import ctypes
import ctypes.wintypes as wt
import json
import pathlib
import sys
import threading
import time

PSP_BUTTONS = {
    "select": 0x0001, "start": 0x0008, "up": 0x0010, "right": 0x0020, "down": 0x0040, "left": 0x0080,
    "l": 0x0100, "r": 0x0200, "triangle": 0x1000, "circle": 0x2000, "cross": 0x4000, "square": 0x8000,
}
# Set 1 scan codes (physical key positions, as games read them); 0xE0xx = extended key.
SCAN = {
    "esc": 0x01, "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06, "6": 0x07, "7": 0x08, "8": 0x09,
    "9": 0x0A, "0": 0x0B, "backspace": 0x0E, "tab": 0x0F, "q": 0x10, "w": 0x11, "e": 0x12, "r": 0x13,
    "t": 0x14, "y": 0x15, "u": 0x16, "i": 0x17, "o": 0x18, "p": 0x19, "enter": 0x1C, "ctrl": 0x1D,
    "a": 0x1E, "s": 0x1F, "d": 0x20, "f": 0x21, "g": 0x22, "h": 0x23, "j": 0x24, "k": 0x25, "l": 0x26,
    "shift": 0x2A, "z": 0x2C, "x": 0x2D, "c": 0x2E, "v": 0x2F, "b": 0x30, "n": 0x31, "m": 0x32,
    "alt": 0x38, "space": 0x39, "f1": 0x3B, "f2": 0x3C, "f3": 0x3D, "f4": 0x3E, "f5": 0x3F, "f6": 0x40,
    "f7": 0x41, "f8": 0x42, "f9": 0x43, "f10": 0x44, "f11": 0x57, "f12": 0x58, "f24": 0x76,
    "up": 0xE048, "down": 0xE050, "left": 0xE04B, "right": 0xE04D, "pageup": 0xE049, "pagedown": 0xE051,
    "home": 0xE047, "end": 0xE04F, "insert": 0xE052, "delete": 0xE053, "win": 0xE05B, "browser_back": 0xE06A,
}
MOUSE = {"mouse_left": (0x02, 0x04), "mouse_right": (0x08, 0x10), "mouse_middle": (0x20, 0x40)}
WHEEL = {"wheel_up": 120, "wheel_down": -120}
REPEAT_DELAY, REPEAT_EVERY, WHEEL_EVERY = 0.40, 0.045, 0.09
PROFILES_PATH = pathlib.Path(__file__).with_name("profiles.json")


def load_profiles(path=PROFILES_PATH):
    profiles = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    for name, profile in profiles.items():
        for part, value in profile.items():
            if part.startswith("buttons"):
                unknown = [b for b in value if b not in PSP_BUTTONS]
                actions = list(value.values())
            elif part.startswith("stick"):
                unknown = [] if value.get("mode") in ("keys", "mouse") else [value.get("mode")]
                actions = [value[d] for d in ("up", "down", "left", "right")] if value.get("mode") == "keys" else []
            else:
                continue
            unknown += [a for a in actions if a not in SCAN and a not in MOUSE and a not in WHEEL]
            if unknown:
                raise ValueError(f"profiles.json: {name}.{part}: unknown {unknown}")
    return profiles


# ---------------------------------------------------------------- backends

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


class SendInputBackend:
    """Windows only."""
    name = "SendInput"
    note = ""

    def __init__(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self.user32.SendInput.restype = wt.UINT
        self.blocked = 0                                # events refused by Windows (locked desktop)

    def _send(self, event):
        if self.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) != 1:
            self.blocked += 1

    def press(self, action, down):
        if action in MOUSE:
            self._send(INPUT(type=0, mi=MOUSEINPUT(dwFlags=MOUSE[action][0 if down else 1])))
            return
        code = SCAN[action]
        flags = 0x0008 | (0x0001 if code > 0xFF else 0) | (0 if down else 0x0002)
        self._send(INPUT(type=1, ki=KEYBDINPUT(wScan=code & 0xFF, dwFlags=flags)))

    def move(self, dx, dy):
        self._send(INPUT(type=0, mi=MOUSEINPUT(dx=dx, dy=dy, dwFlags=0x0001)))

    def wheel(self, amount):
        self._send(INPUT(type=0, mi=MOUSEINPUT(mouseData=amount & 0xFFFFFFFF, dwFlags=0x0800)))


class DryRunBackend:
    """Records events and injects nothing (--dry-input and the tests)."""
    name = "dry run"
    note = ""

    def __init__(self):
        self.events, self.held, self.blocked = [], set(), 0

    def _log(self, event):
        self.events.append(event)
        del self.events[:-2000]

    def press(self, action, down):
        (self.held.add if down else self.held.discard)(action)
        self._log((action, down))

    def move(self, dx, dy):
        self._log(("move", dx, dy))

    def wheel(self, amount):
        self._log(("wheel", amount))


class ViewOnlyBackend:
    """The picture streams, PSP buttons are shown on the page but not passed on."""
    name = "view only"
    blocked = 0

    def __init__(self, note):
        self.note = note

    def press(self, action, down):
        pass

    def move(self, dx, dy):
        pass

    def wheel(self, amount):
        pass


def system_backend():
    """Input for this computer. Missing packages never stop the stream."""
    if sys.platform == "win32":
        return SendInputBackend()
    import input_macos
    for backend in (input_macos.QuartzBackend, input_macos.PynputBackend):
        try:
            return backend()
        except Exception:                               # not installed, or no display to talk to
            continue
    package = "pyobjc-framework-Quartz" if sys.platform == "darwin" else "pynput"
    return ViewOnlyBackend(f"View only: install {package} to control this computer")


class XUSB_REPORT(ctypes.Structure):
    _fields_ = [("wButtons", wt.WORD), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class VigemPad:
    """Virtual Xbox 360 pad through an already installed ViGEmBus. Never installs anything."""
    BUTTONS = {"up": 0x1, "down": 0x2, "left": 0x4, "right": 0x8, "start": 0x10, "select": 0x20, "l": 0x100,
               "r": 0x200, "cross": 0x1000, "circle": 0x2000, "square": 0x4000, "triangle": 0x8000}
    OK = 0x20000000

    def __init__(self, library=None):
        if library is None:
            if sys.platform != "win32":
                raise RuntimeError("the Xbox pad needs Windows with ViGEmBus; choose another layout")
            path = pathlib.Path(__file__).with_name("ViGEmClient.dll")
            if not path.exists():
                raise RuntimeError("ViGEmClient.dll is not next to the streamer")
            library = ctypes.CDLL(str(path))
        self.dll = library
        for name, result, args in (
                ("vigem_alloc", ctypes.c_void_p, []), ("vigem_free", None, [ctypes.c_void_p]),
                ("vigem_connect", ctypes.c_uint32, [ctypes.c_void_p]), ("vigem_disconnect", None, [ctypes.c_void_p]),
                ("vigem_target_x360_alloc", ctypes.c_void_p, []), ("vigem_target_free", None, [ctypes.c_void_p]),
                ("vigem_target_add", ctypes.c_uint32, [ctypes.c_void_p] * 2),
                ("vigem_target_remove", ctypes.c_uint32, [ctypes.c_void_p] * 2),
                ("vigem_target_x360_update", ctypes.c_uint32, [ctypes.c_void_p, ctypes.c_void_p, XUSB_REPORT])):
            function = getattr(library, name)
            function.restype, function.argtypes = result, args
        self.client = self.dll.vigem_alloc()
        code = self.dll.vigem_connect(self.client)
        if code != self.OK:
            self.dll.vigem_free(self.client)
            raise RuntimeError(f"ViGEmBus is not available (0x{code & 0xFFFFFFFF:08X})")
        self.target = self.dll.vigem_target_x360_alloc()
        if self.dll.vigem_target_add(self.client, self.target) != self.OK:
            self.dll.vigem_target_free(self.target)
            self.dll.vigem_disconnect(self.client)
            self.dll.vigem_free(self.client)
            raise RuntimeError("ViGEmBus refused the virtual pad")

    def update(self, buttons, x, y):
        report = XUSB_REPORT(sThumbLX=int(x * 32767), sThumbLY=int(-y * 32767))
        for name, bit in self.BUTTONS.items():
            if buttons & PSP_BUTTONS[name]:
                report.wButtons |= bit
        self.dll.vigem_target_x360_update(self.client, self.target, report)

    def close(self):
        self.dll.vigem_target_remove(self.client, self.target)
        self.dll.vigem_target_free(self.target)
        self.dll.vigem_disconnect(self.client)
        self.dll.vigem_free(self.client)


# ---------------------------------------------------------------- state machine

def stick_vector(lx, ly, deadzone):
    """0..255 axes -> (x, y) in -1..1 with a radial dead zone; y points down."""
    x, y = (lx - 127.5) / 127.5, (ly - 127.5) / 127.5
    length = (x * x + y * y) ** 0.5
    if length <= deadzone:
        return 0.0, 0.0
    scale = min(1.0, (length - deadzone) / (1 - deadzone)) / length
    return x * scale, y * scale


class Mapper:
    """A button keeps the action it was pressed with, also when L is released before it."""

    def __init__(self, backend, profile, pad_factory=VigemPad):
        self.backend, self.pad_factory = backend, pad_factory
        self.lock = threading.RLock()
        self.counts = {}            # action -> number of sources holding it
        self.latched = {}           # source -> action
        self.since = {}             # source -> [time pressed, time of the last repeat]
        self.buttons, self.axes = 0, (128, 128)
        self.rest = [0.0, 0.0]
        self.pad = None
        self.pad_error = ""
        self.profile = {}
        self.set_profile(profile)

    def set_profile(self, profile):
        with self.lock:
            self.release_all()
            if self.pad:
                self.pad.close()
                self.pad = None
            self.profile, self.pad_error = profile, ""
            if profile.get("backend") == "vigem":
                try:
                    self.pad = self.pad_factory()
                except (RuntimeError, OSError, AttributeError) as error:
                    self.pad_error = str(error)

    def _hold(self, source, action, now):
        self.latched[source] = action
        self.since[source] = [now, now]
        if action in WHEEL:
            self.backend.wheel(WHEEL[action])
            return
        self.counts[action] = self.counts.get(action, 0) + 1
        if self.counts[action] == 1:
            self.backend.press(action, True)

    def _free(self, source):
        action = self.latched.pop(source, None)
        self.since.pop(source, None)
        if action is None or action in WHEEL:
            return
        self.counts[action] -= 1
        if self.counts[action] == 0:
            del self.counts[action]
            self.backend.press(action, False)

    def _layer(self, part):
        for modifier in ("l", "r"):
            if self.buttons & PSP_BUTTONS[modifier] and f"{part}_{modifier}" in self.profile:
                return self.profile[f"{part}_{modifier}"]
        return None

    def _stick(self):
        x, y = stick_vector(*self.axes, self.profile.get("deadzone", 0.25))
        return self._layer("stick") or self.profile.get("stick", {}), x, y

    def update(self, buttons, lx, ly, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            self.buttons, self.axes = buttons, (lx, ly)
            if self.profile.get("backend") == "vigem":
                if self.pad:
                    self.pad.update(buttons, *stick_vector(lx, ly, self.profile.get("deadzone", 0.1)))
                return
            layer = self._layer("buttons") or {}
            for name, mask in PSP_BUTTONS.items():
                if not buttons & mask:
                    self._free(name)
                elif name not in self.latched:
                    action = layer.get(name) or self.profile.get("buttons", {}).get(name)
                    if action:
                        self._hold(name, action, now)
            stick, x, y = self._stick()
            wanted = set()
            if stick.get("mode") == "keys" and (x or y):        # 8 directions, 45 degrees each
                size = (x * x + y * y) ** 0.5
                wanted = {d for d, on in (("left", x < -0.383 * size), ("right", x > 0.383 * size),
                                          ("up", y < -0.383 * size), ("down", y > 0.383 * size)) if on}
            for direction in ("up", "down", "left", "right"):
                source = f"stick_{direction}"
                if direction not in wanted:
                    self._free(source)
                elif source not in self.latched:
                    self._hold(source, stick[direction], now)

    def tick(self, dt, now=None):
        """Called about 120 times per second: pointer motion, key repeat and wheel repeat."""
        now = time.monotonic() if now is None else now
        with self.lock:
            stick, x, y = self._stick()
            if stick.get("mode") == "mouse" and (x or y):
                size = (x * x + y * y) ** 0.5
                gain = stick["speed"] * size ** (stick.get("curve", 1.0) - 1) * dt
                self.rest[0] += x * gain
                self.rest[1] += y * gain
                dx, dy = int(self.rest[0]), int(self.rest[1])
                if dx or dy:
                    self.rest[0] -= dx
                    self.rest[1] -= dy
                    self.backend.move(dx, dy)
            else:
                self.rest = [0.0, 0.0]
            repeat = self.profile.get("repeat", ())
            for source, (pressed, last) in self.since.items():
                action = self.latched[source]
                if action in WHEEL and now - last >= WHEEL_EVERY:
                    self.backend.wheel(WHEEL[action])
                elif action in repeat and now - pressed >= REPEAT_DELAY and now - last >= REPEAT_EVERY:
                    self.backend.press(action, True)
                else:
                    continue
                self.since[source][1] = now

    def release_all(self):
        """Safety: nothing stays pressed after a disconnect, a profile change or a shutdown."""
        with self.lock:
            for source in list(self.latched):
                self._free(source)
            self.buttons, self.axes, self.rest = 0, (128, 128), [0.0, 0.0]
            if self.pad:
                self.pad.update(0, 0.0, 0.0)

    def close(self):
        with self.lock:
            self.release_all()
            if self.pad:
                self.pad.close()
                self.pad = None

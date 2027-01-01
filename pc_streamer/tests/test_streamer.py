"""Unit tests. Nothing here injects real input, captures the screen or uses the default ports."""
import json
import math
import pathlib
import socket
import subprocess
import sys
import time
import types
import urllib.error
import urllib.request

import numpy as np
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import audio
import capture
import desktop_posix
import input_macos as M
import input_map as I
import jpeg_rate as J
import protocol as P
import streamer as S
import web

B = I.PSP_BUTTONS
PROFILES = I.load_profiles()


# ---------------------------------------------------------------- protocol
def test_header_layout_matches_the_psp_client():
    raw = P.pack(P.VIDEO_JPEG, b"abc", seq=0x01020304, flags=5, extra=0x0A0B)
    assert raw == b"PSPS" + bytes([1, 5, 0x0B, 0x0A, 4, 3, 2, 1, 3, 0, 0, 0]) + b"abc"
    assert P.INPUT.size == 10


def test_parser_accepts_any_split():
    stream = b"".join(P.pack(P.INPUT_STATE, P.INPUT.pack(i, 1, 2, 3), seq=i) for i in range(20))
    for size in (1, 7, 16, 26, 27, 1000):
        parser, got = P.Parser(), []
        for i in range(0, len(stream), size):
            got += parser.feed(stream[i:i + size])
        assert [m[3] for m in got] == list(range(20)) and not parser.buf


def test_parser_rejects_garbage_and_huge_payloads():
    with pytest.raises(P.ProtocolError):
        P.Parser().feed(b"GET / HTTP/1.1\r\n\r\n")
    with pytest.raises(P.ProtocolError):
        P.Parser().feed(P.HEADER.pack(b"PSPS", 3, 0, 0, 0, 1 << 30))


# ---------------------------------------------------------------- byte budget
def fake_encoder(scale):
    return lambda _frame, q: b"x" * int(scale * math.exp(q / 28))


@pytest.mark.parametrize("scale", [700, 1500, 3000])
def test_controller_converges_to_the_budget(scale):
    c = J.ByteBudgetController(12 * 1024)
    sizes = [len(c.encode(None, fake_encoder(scale))[0]) for _ in range(60)]
    assert max(sizes) <= 12 * 1024 * c.TOLERANCE
    assert all(0.85 * 12 * 1024 < s for s in sizes[-10:])


def test_controller_limits_and_scene_change():
    c = J.ByteBudgetController()
    for _ in range(60):
        _, q = c.encode(None, fake_encoder(50))
    assert q == J.QMAX
    data, q = c.encode(None, fake_encoder(3000))         # one frame later the scene is complex
    assert len(data) <= c.budget * c.TOLERANCE
    for _ in range(5):
        data, q = c.encode(None, fake_encoder(60000))
    assert q == J.QMIN
    assert len(data) / c.min_interval(len(data), 25) <= c.budget * c.TOLERANCE * 25 * 1.001
    # At >= 30 Hz target, min_interval enforces at least a 30 Hz floor instead of stalling below 30 fps
    assert c.min_interval(len(data), 40) <= 1.0 / 30.0 + 1e-6
    c.set_budget(1)
    assert c.budget == J.BUDGET_MIN
    c.set_budget(10**9)
    assert c.budget == J.BUDGET_MAX


def test_real_jpeg_is_baseline_420():
    rng = np.random.default_rng(0)
    noise = rng.integers(0, 255, (J.HEIGHT, J.WIDTH, 4), np.uint8)
    data, q = J.ByteBudgetController().encode(noise)
    assert q == J.QMIN
    sof = data.index(b"\xff\xc0")                       # baseline start-of-frame marker
    assert (int.from_bytes(data[sof + 5:sof + 7], "big"), int.from_bytes(data[sof + 7:sof + 9], "big")) == (272, 480)
    assert data[sof + 11] == 0x22                        # luma sampled 2x2 = 4:2:0


# ---------------------------------------------------------------- input mapping
def mapper(name="arpg_genshin"):
    backend = I.DryRunBackend()
    return I.Mapper(backend, PROFILES[name]), backend


def test_press_and_release_edges():
    m, b = mapper()
    m.update(B["cross"], 128, 128)
    m.update(B["cross"], 128, 128)
    m.update(0, 128, 128)
    assert b.events == [("space", True), ("space", False)]


def test_layer_button_keeps_its_action_when_l_is_released_first():
    m, b = mapper()
    m.update(B["l"], 128, 128)
    m.update(B["l"] | B["cross"], 128, 128)
    m.update(B["cross"], 128, 128)
    assert b.held == {"f"}
    m.update(0, 128, 128)
    assert b.events == [("f", True), ("f", False)]


def test_stick_diagonal_and_switch_to_mouse_look():
    m, b = mapper()
    m.update(0, 255, 0)
    assert b.held == {"w", "d"}
    m.update(B["l"], 255, 128)
    assert b.held == set()
    for _ in range(12):
        m.tick(1 / 120)
    dx = sum(e[1] for e in b.events if e[0] == "move")
    assert 100 <= dx <= 111 and all(e[2] == 0 or abs(e[2]) <= 1 for e in b.events if e[0] == "move")


def test_dead_zone_ignores_a_worn_stick():
    m, b = mapper()
    for x, y in ((128, 128), (150, 110), (105, 140)):
        m.update(0, x, y)
        m.tick(0.1)
    assert b.events == []


def test_two_sources_share_one_key():
    m, b = mapper("action_2d")
    m.update(B["left"], 0, 128)                          # D-pad and stick both mean "left"
    m.update(0, 0, 128)
    assert b.held == {"left"} and b.events == [("left", True)]
    m.update(0, 128, 128)
    assert b.held == set()


def test_repeat_and_wheel():
    m, b = mapper("desktop_mouse")
    m.update(B["down"], 128, 128, now=0)
    for i in range(1, 101):
        m.tick(0.01, now=i / 100)
    presses = b.events.count(("down", True))
    assert 9 <= presses <= 15 and b.events.count(("down", False)) == 0
    m.update(B["l"], 128, 128, now=2)
    m.update(B["l"] | B["down"], 128, 128, now=2)
    assert b.events[-1] == ("wheel", -120)


@pytest.mark.parametrize("how", ["release_all", "close", "profile"])
def test_nothing_stays_pressed(how):
    m, b = mapper()
    m.update(B["square"] | B["circle"] | B["r"], 0, 0)
    assert b.held == {"mouse_left", "e", "mouse_right", "w", "a"}
    m.set_profile(PROFILES["desktop_mouse"]) if how == "profile" else getattr(m, how)()
    assert b.held == set() and m.counts == {}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows structure")
def test_sendinput_structure_size():
    assert I.ctypes.sizeof(I.INPUT) == 40                # what 64-bit Windows expects


def test_missing_vigem_is_reported_not_installed():
    m, b = mapper("xbox_pad")
    m.update(B["cross"], 0, 0)
    assert "ViGEm" in m.pad_error and b.events == []


def test_vigem_pad_with_a_fake_library():
    class Function:
        def __init__(self, result, log):
            self.result, self.log = result, log

        def __call__(self, *args):
            self.log.append(args)
            return self.result

    class Library:
        def __init__(self):
            self.log = []

        def __getattr__(self, name):
            f = Function(1 if name.endswith("alloc") else I.VigemPad.OK, self.log)
            setattr(self, name, f)
            return f

    library = Library()
    m = I.Mapper(I.DryRunBackend(), PROFILES["xbox_pad"], lambda: I.VigemPad(library))
    m.update(B["cross"] | B["up"], 255, 0)
    report = library.log[-1][2]
    assert report.wButtons == 0x1001 and report.sThumbLX > 20000 and report.sThumbLY > 20000
    m.release_all()
    assert library.log[-1][2].wButtons == 0 and library.log[-1][2].sThumbLX == 0
    m.close()


def test_bad_profile_is_rejected(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"x": {"buttons": {"cross": "nokey"}}}))
    with pytest.raises(ValueError, match="nokey"):
        I.load_profiles(path)


# ---------------------------------------------------------------- audio, geometry
def test_resampler_is_continuous_and_keeps_pitch():
    t = np.arange(48000) / 48000
    tone = (10000 * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
    raw = np.repeat(tone, 2).tobytes()
    r = audio.Resampler(48000, 2)
    parts = [r.process(raw[i:i + 1764]) for i in range(0, len(raw), 1764)]      # uneven 441-frame blocks
    whole = audio.Resampler(48000, 2).process(raw)
    joined = np.concatenate(parts)
    assert abs(len(joined) - 16000) <= 2 and np.array_equal(joined, whole)
    spectrum = np.abs(np.fft.rfft(joined[:16000 - 2]))
    assert abs(np.argmax(spectrum) * 16000 / 15998 - 440) < 2
    r441 = audio.Resampler(44100, 1)
    assert abs(sum(len(r441.process(np.zeros(441, np.int16).tobytes())) for _ in range(100)) - 16000) <= 2


def test_fit_keeps_the_aspect_ratio():
    assert capture.fit(2560, 1440) == (0, 0, 480, 272)
    x, y, w, h = capture.fit(1000, 1000)
    assert (w, h) == (272, 272) and x == 104 and y == 0


# ---------------------------------------------------------------- sockets
class FakeCapture(capture.Capture):
    """Delivers changing synthetic frames instead of the desktop."""
    def run(self):
        n = 0
        while not self.stopping:
            n += 1
            image = np.full((272, 480, 4), n % 255, np.uint8)
            if self.active.is_set():
                self._publish(image)
            time.sleep(0.01)


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(S, "Capture", FakeCapture)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    h = S.Streamer({"port": port, "audio": False}, PROFILES, I.DryRunBackend(), save=False)
    h.start()
    yield h
    h.stop()


def wait_for(condition, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


class FakePSP:
    def __init__(self, sock):
        self.sock, self.parser = sock, P.Parser(P.MAX_TO_PSP)
        sock.settimeout(0.05)

    def read(self, seconds):
        got, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                got += self.parser.feed(self.sock.recv(65536))
            except socket.timeout:
                pass
        return got

    def pad(self, buttons, x=128, y=128, ack=None):
        self.sock.sendall(P.pack(P.INPUT_STATE, P.INPUT.pack(buttons, x, y, 0),
                                 flags=ack is not None, extra=ack or 0))


def test_three_pipelined_frames_until_the_psp_acknowledges(host):
    host.set_mode("listen", "127.0.0.1")
    psp = FakePSP(socket.create_connection(("127.0.0.1", host.settings["port"])))
    frames = [m[3] for m in psp.read(0.5) if m[0] == P.VIDEO_JPEG]
    assert frames == [1, 2, 3]
    psp.pad(0, ack=3)
    assert [m[3] for m in psp.read(0.3) if m[0] == P.VIDEO_JPEG] == [4, 5, 6]


def test_480x272_delta_rects_and_stationary_refinement():
    c = J.ByteBudgetController(11 * 1024)
    enc = J.FrameStreamEncoder(c)
    base = np.full((J.HEIGHT, J.WIDTH, 4), 40, np.uint8)
    base[:, :, 3] = 255

    # 1. First frame is always a full 480x272 keyframe
    kind, data, q1, tag = enc.encode_next(base, allow_rect=True)
    assert kind == P.VIDEO_JPEG and tag == "key"

    # 2. Small dirty region -> 16x16 MCU-aligned VIDEO_RECT payload, much smaller than full frame
    changed = base.copy()
    changed[50:80, 100:145, :3] = 220
    kind, rect_payload, q_rect, tag = enc.encode_next(changed, allow_rect=True)
    assert kind == P.VIDEO_RECT and tag == "rect"
    rx, ry, rw, rh = P.RECT.unpack_from(rect_payload)
    assert rx % 16 == 0 and ry % 16 == 0 and rw % 16 == 0 and rh % 16 == 0
    assert rx <= 100 and rx + rw >= 145 and ry <= 50 and ry + rh >= 80
    sof = rect_payload.index(b"\xff\xc0", P.RECT.size)
    assert (int.from_bytes(rect_payload[sof + 5:sof + 7], "big"),
            int.from_bytes(rect_payload[sof + 7:sof + 9], "big")) == (rh, rw)

    # 3. Stationary frame after low-Q motion -> triggers high-Q 480x272 refinement once, then skips duplicates
    c.quality = 55.0
    enc.refined = False
    kind, ref_data, q_ref, tag = enc.encode_next(changed, allow_rect=True)
    assert kind == P.VIDEO_JPEG and tag == "refine" and q_ref >= 84
    assert enc.encode_next(changed, allow_rect=True) is None


def test_psp_resolution_sharpener_and_ctrl_caps_negotiation(host):
    src = np.zeros((1080, 1920, 4), np.uint8)
    src[:, 960:, :3] = 200
    dst = np.zeros((272, 480, 4), np.uint8)
    capture.resize_for_psp(src, 480, 272, dst)
    assert dst.shape == (272, 480, 4) and dst[136, 10, 0] < 10 and dst[136, 470, 0] > 190 and dst[0, 0, 3] == 255

    host.set_mode("listen", "127.0.0.1")
    psp = FakePSP(socket.create_connection(("127.0.0.1", host.settings["port"])))
    psp.sock.sendall(P.pack(P.CONTROL, bytes([P.CTRL_CAPS, P.CAP_VIDEO_RECT])))
    assert wait_for(lambda: host.status()["delta_mode"] is True)
    psp.sock.close()


def test_auto_discovery_via_udp_beacon_and_reconnect(host, monkeypatch):
    monkeypatch.setattr(S, "local_lan_ipv4s", lambda: [])   # allow 127.0.0.1 loopback in unit test
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(3)
    psp_port = listener.getsockname()[1]

    host.update_settings({"port": psp_port, "psp_ip": ""})
    host.set_mode("auto")
    assert wait_for(lambda: host.state == "searching")

    # Simulate PSP broadcasting PSPS_HELLO UDP beacon -> Mac auto-connects without manual IP entry
    assert S.parse_beacon(b"garbage", "127.0.0.1", psp_port) is None
    beacon_pkt = P.BEACON.pack(P.BEACON_MAGIC, 2, psp_port)
    assert S.parse_beacon(beacon_pkt, "127.0.0.1", 12580) == ("127.0.0.1", psp_port)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.sendto(beacon_pkt, ("127.0.0.1", psp_port))

    conn, _ = listener.accept()
    psp = FakePSP(conn)
    assert wait_for(lambda: host.state == "streaming" and host.settings["psp_ip"] == "127.0.0.1")

    # When PSP disconnects, host automatically returns to "searching" ready for next session
    psp.sock.close()
    assert wait_for(lambda: host.state == "searching")
    listener.close()


@pytest.mark.parametrize("how", ["close", "bye", "garbage", "silence"])
def test_keys_are_released_when_the_psp_goes_away(host, how):
    host.set_mode("listen", "127.0.0.1")
    psp = FakePSP(socket.create_connection(("127.0.0.1", host.settings["port"])))
    psp.pad(B["square"], 0, 128)
    held = host.mapper.backend.held
    assert wait_for(lambda: held == {"mouse_left", "a"})
    if how == "close":
        psp.sock.close()
    elif how == "bye":
        psp.sock.sendall(P.pack(P.CONTROL, bytes([P.CTRL_BYE, 0])))
    elif how == "garbage":
        psp.sock.sendall(b"\0" * 64)
    assert wait_for(lambda: not held, 1.0)
    assert not host.mapper.backend.held


def test_connect_out_ping_and_stop_releases_keys(host):
    listener = socket.create_server(("127.0.0.1", host.settings["port"]))
    listener.settimeout(3)
    host.update_settings({"psp_ip": "127.0.0.1"})
    host.set_mode("connect")
    psp = FakePSP(listener.accept()[0])
    psp.sock.sendall(P.pack(P.PING, b"abcd"))
    psp.pad(B["circle"])
    got = psp.read(0.3)
    assert (P.PONG, b"abcd") in [(m[0], m[4]) for m in got] and any(m[0] == P.INFO for m in got)
    assert host.mapper.backend.held == {"e"}
    host.set_mode("idle")
    assert wait_for(lambda: host.state == "idle" and not host.mapper.backend.held)
    listener.close()


def test_ports_are_exclusive(host):
    taken = S.exclusive_listener("127.0.0.1", host.settings["port"], "--port")
    with pytest.raises(RuntimeError, match="--port"):
        host.set_mode("listen", "127.0.0.1")
    with pytest.raises(RuntimeError, match="--web-port"):
        web.serve(host, host.settings["port"], None)
    taken.close()


def test_settings_validation(host):
    for bad in ({"fps": 500}, {"psp_ip": "8.8.8.8"}, {"psp_ip": "x"}, {"profile": "?"}, {"nope": 1},
                {"source": "window:abc"}, {"audio": "yes"}):
        with pytest.raises(ValueError):
            host.update_settings(bad)
    assert S.is_local_peer("192.168.0.9") and not S.is_local_peer("93.184.216.34")


def test_web_page_rejects_other_sites(host):
    import threading
    quit_event = threading.Event()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = web.serve(host, port, quit_event)
    base = f"http://127.0.0.1:{port}"

    def request(path, data=None, **headers):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, data, headers), timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as error:
            return error.code

    assert request("/api/status") == 200 and request("/") == 200 and request("/api/sources") == 200
    assert request("/api/status", Host="evil.example") == 403
    assert request("/api/quit", b"{}") == 403 and not quit_event.is_set()
    assert request("/api/settings", b'{"fps":20}', **{"X-PSPStream": "1"}) == 200 and host.settings["fps"] == 20
    assert request("/api/settings", b'{"fps":0}', **{"X-PSPStream": "1"}) == 400
    server.shutdown()


# ---------------------------------------------------------------- macOS and Linux
class FakeQuartz(types.SimpleNamespace):
    """Records posted events; constants are their own names."""
    def __init__(self):
        super().__init__(posted=[], cursor=(100.0, 100.0))

    def __getattr__(self, name):
        if name.startswith("kCG"):
            return name
        raise AttributeError(name)

    def CGEventCreate(self, _source):
        return None

    def CGEventGetLocation(self, _event):
        return types.SimpleNamespace(x=self.cursor[0], y=self.cursor[1])

    def CGEventCreateKeyboardEvent(self, _source, code, down):
        return {"key": code, "down": down, "flags": 0}

    def CGEventCreateMouseEvent(self, _source, kind, point, button):
        return {"mouse": kind, "at": point, "button": button}

    def CGEventCreateScrollWheelEvent(self, _source, _unit, _axes, lines):
        return {"wheel": lines}

    def CGEventGetFlags(self, event):
        return event["flags"]

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventSetIntegerValueField(self, event, field, value):
        event[field] = value

    def CGEventPost(self, _tap, event):
        self.posted.append(event)


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(desktop_posix, "_monitors", (time.monotonic() + 1e6, [(0, 0, 1440, 900)]))
    quartz = FakeQuartz()
    return M.QuartzBackend(quartz, allowed=lambda: True), quartz.posted


def test_every_action_has_a_macos_key():
    assert set(I.SCAN) == set(M.KEYCODES) | set(M.CHORDS) and set(I.MOUSE) == set(M.MOUSE_BUTTONS)
    codes = list(M.KEYCODES.values())
    assert len(set(codes)) == len(codes)


def test_macos_keys_modifiers_and_repeat(mac):
    b, posted = mac
    for action, down in (("shift", True), ("w", True), ("w", True), ("w", False), ("shift", False), ("browser_back", True)):
        b.press(action, down)
    assert [(e["key"], e["down"], e["flags"]) for e in posted] == [
        (56, True, 0x20000), (13, True, 0x20000), (13, True, 0x20000), (13, False, 0x20000), (56, False, 0),
        (33, True, 0x100000)]
    assert [bool(e.get("kCGKeyboardEventAutorepeat")) for e in posted] == [False, False, True, False, False, False]


def test_macos_pointer_moves_drags_and_stays_on_the_display(mac):
    b, posted = mac
    b.move(5, -3)
    b.move(5, -3)                                       # the system pointer still reports the old place
    assert posted[-1]["at"] == (110, 94) and posted[-1]["mouse"] == "kCGEventMouseMoved"
    assert (posted[-1]["kCGMouseEventDeltaX"], posted[-1]["kCGMouseEventDeltaY"]) == (5, -3)
    b.press("mouse_left", True)
    b.move(5000, 0)
    assert posted[-1]["mouse"] == "kCGEventLeftMouseDragged" and posted[-1]["at"] == (1439, 94)
    b.press("mouse_left", False)
    b.wheel(-120)
    assert posted[-1] == {"wheel": -3}


def test_macos_double_click(mac):
    b, posted = mac
    for _ in range(2):
        b.press("mouse_left", True)
        b.press("mouse_left", False)
    b.press("mouse_right", True)
    assert [e["kCGMouseEventClickState"] for e in posted] == [1, 1, 2, 2, 1]


def test_macos_without_accessibility_says_so():
    assert "Accessibility" in M.QuartzBackend(FakeQuartz(), allowed=lambda: False).note


def test_only_a_virtual_device_is_recorded_never_the_microphone():
    assert audio.pick_virtual_input([("MacBook Pro Microphone", 1), ("BlackHole 2ch", 2)]) == 1
    with pytest.raises(RuntimeError, match="BlackHole"):
        audio.pick_virtual_input([("MacBook Pro Microphone", 1), ("BlackHole 2ch", 0)])


def test_pillow_fallback_writes_the_same_kind_of_jpeg(monkeypatch):
    monkeypatch.setattr(J, "simplejpeg", None)
    frame = np.zeros((J.HEIGHT, J.WIDTH, 4), np.uint8)
    frame[..., 2] = 200                                  # red in BGRA
    data = J.encode(frame, 80)
    sof = data.index(b"\xff\xc0")
    assert data[sof + 11] == 0x22 and int.from_bytes(data[sof + 5:sof + 7], "big") == 272
    from PIL import Image
    import io
    r, g, blue = Image.open(io.BytesIO(data)).getpixel((240, 136))
    assert r > 180 and g < 20 and blue < 20


DARWIN = """
import ctypes, socket, sys, threading, time, webbrowser, subprocess, http.server, multiprocessing
import numpy, cv2, simplejpeg, mss, types
sys.path.insert(0, sys.argv[1])
sys.platform = "darwin"
for name in ("WinDLL", "windll", "oledll", "WINFUNCTYPE", "WinError"):
    if hasattr(ctypes, name):
        delattr(ctypes, name)
for name in ("dxcam", "pyaudiowpatch", "pyaudio", "sounddevice", "Quartz", "pynput", "desktop_win32"):
    sys.modules[name] = None                    # import raises ImportError
for name in ("SO_EXCLUSIVEADDRUSE",):
    if hasattr(socket, name):
        delattr(socket, name)
signal = __import__("signal")
if hasattr(signal, "SIGBREAK"):
    del signal.SIGBREAK

class Screen:                                   # a display that is black: no permission
    monitors = [{}, {"left": -800, "top": 0, "width": 800, "height": 600}, {"left": 0, "top": 0, "width": 1440, "height": 900}]
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def close(self): pass
    def grab(self, m):
        return types.SimpleNamespace(raw=bytes(m["width"] * m["height"] * 4), width=m["width"], height=m["height"])
mss.MSS = Screen

import main, capture, input_map, streamer
import protocol as P
assert list(capture.BACKENDS) == ["mss"] and capture.monitors()[0] == (0, 0, 1440, 900) and capture.windows() == []
backend = input_map.system_backend()
assert backend.name == "view only" and "pyobjc-framework-Quartz" in backend.note
profiles = input_map.load_profiles()
assert streamer.check_settings({"backend": "dxcam"}, profiles) == {"backend": "mss"}
assert streamer.DEFAULTS["audio"] is False
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
host = streamer.Streamer({"port": port, "audio": True}, profiles, backend, save=False)
host.start(); host.set_mode("listen", "127.0.0.1")
sock = socket.create_connection(("127.0.0.1", port), 3); sock.settimeout(3)
parser, kinds, end = P.Parser(P.MAX_TO_PSP), [], time.monotonic() + 5
sock.sendall(P.pack(P.INPUT_STATE, P.INPUT.pack(0x4000, 0, 0, 0)))
while P.VIDEO_JPEG not in kinds and time.monotonic() < end:
    kinds += [m[0] for m in parser.feed(sock.recv(65536))]
time.sleep(0.3)
status = host.status()
host.stop()
assert P.VIDEO_JPEG in kinds, status
assert "Screen Recording" in status["capture"] and status["audio"].startswith("no sound"), status
assert "View only" in status["input_error"] and "space" in status["held"], status
print("darwin ok")
"""


def test_macos_code_path_without_any_optional_package():
    """Windows and macOS modules removed in a fresh process: streaming works, input and sound explain themselves."""
    here = pathlib.Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, "-c", DARWIN, str(here)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "darwin ok" in done.stdout, done.stderr

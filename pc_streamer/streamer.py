"""Connection handling and the send/receive loops for one PSP at a time."""
import collections
import ipaddress
import json
import pathlib
import socket
import sys
import threading
import time

import protocol as P
from audio import Audio
from capture import BACKENDS, DEFAULT_BACKEND, Capture
from input_map import Mapper
from jpeg_rate import ByteBudgetController, FrameStreamEncoder

MAX_IN_FLIGHT = 3           # pipelined frames (1 decoding + 1 queued + 1 on Wi-Fi) to sustain >=30 Hz
RELEASE_AFTER = 0.5         # seconds without a pad packet: let go of all keys
DEAD_AFTER = 5.0            # seconds without any packet: drop the connection
SETTINGS_PATH = pathlib.Path(__file__).with_name("settings.json")
DEFAULTS = {"psp_ip": "", "port": 12580, "source": "monitor:0", "backend": DEFAULT_BACKEND, "fps": 40,
            "budget_kb": 11, "audio": sys.platform == "win32", "profile": "arpg_genshin", "input": True, "cursor": True}


def exclusive_listener(host, port, option):
    """TCP listener that never shares its port; SystemExit-friendly message if it is taken."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        sock.listen(4)
    except OSError as error:
        sock.close()
        raise RuntimeError(f"Port {port} on {host} is not free ({error.strerror}). "
                           f"Close the other program or choose another port with {option}.") from None
    return sock


def is_local_peer(ip):
    """Loopback, private and link-local addresses only: the stream shows the desktop and takes input."""
    address = ipaddress.ip_address(ip)
    return address.is_private or address.is_loopback or address.is_link_local


def check_settings(changes, profiles):
    """Validate a partial settings dict; returns it with proper types."""
    out = {}
    for key, value in changes.items():
        if key not in DEFAULTS:
            raise ValueError(f"unknown setting: {key}")
        if key in ("audio", "input", "cursor"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
        elif key in ("fps", "port", "budget_kb"):
            low, high = {"fps": (5, 60), "port": (1, 65535), "budget_kb": (6, 25)}[key]
            value = (float if key == "budget_kb" else int)(value)
            if not low <= value <= high:
                raise ValueError(f"{key} must be between {low} and {high}")
        elif key == "psp_ip":
            value = str(value).strip()
            if value and not is_local_peer(value):
                raise ValueError("the PSP address must be a local network address")
        elif key == "backend":
            if value not in ("dxcam", "mss"):
                raise ValueError("backend must be dxcam or mss")
            if value not in BACKENDS:
                value = DEFAULT_BACKEND
        elif key == "profile" and value not in profiles:
            raise ValueError(f"unknown profile: {value}")
        elif key == "source":
            kind, _, number = str(value).partition(":")
            if kind not in ("monitor", "window") or not number.isdigit():
                raise ValueError("source must be monitor:N or window:HANDLE")
        out[key] = value
    return out


class Streamer:
    def __init__(self, settings, profiles, input_backend, save=True):
        self.settings = dict(DEFAULTS, **settings)
        self.profiles, self.save = profiles, save
        self.wake = threading.Condition()
        self.mapper = Mapper(input_backend, profiles[self.settings["profile"]])
        self.capture = Capture(lambda: (self.settings["source"], self.settings["backend"],
                                        self.settings["fps"], self.settings["cursor"]))
        self.audio = Audio(self._notify)
        self.controller = ByteBudgetController(int(self.settings["budget_kb"] * 1024))
        self.encoder = FrameStreamEncoder(self.controller)
        self.mode, self.state, self.message = "idle", "idle", ""
        self.generation = 0
        self.stopping = False
        self.listener = self.sock = None
        self.peer = ""
        self.psp_audio = True
        self.psp_caps = 0
        self.control = collections.deque()
        self.started = 0.0
        self.sessions = 0
        self.totals = {"frames": 0, "bytes": 0, "inputs": 0, "delta_frames": 0, "refined_frames": 0}
        self._reset_stats()
        self.threads = [threading.Thread(target=self._run, daemon=True, name="connection"),
                        threading.Thread(target=self._input_loop, daemon=True, name="input")]

    def start(self):
        for thread in [self.capture, self.audio, *self.threads]:
            thread.start()

    def _notify(self):
        with self.wake:
            self.wake.notify_all()

    def set_mode(self, mode, bind="0.0.0.0"):
        """idle, connect (PC -> PSP) or listen (PSP -> PC). Raises RuntimeError if the port is taken."""
        with self.wake:
            listener = None
            if mode == "listen":
                if self.listener:
                    self.listener.close()
                    self.listener = None
                listener = exclusive_listener(bind, self.settings["port"], "--port")
                listener.settimeout(0.3)
            elif mode == "connect" and not self.settings["psp_ip"]:
                raise ValueError("enter the address shown on the PSP first")
            if self.listener:
                self.listener.close()
            self.listener, self.mode, self.message = listener, mode, ""
            self.generation += 1
            self._drop()
            self.wake.notify_all()

    def update_settings(self, changes):
        changes = check_settings(changes, self.profiles)
        self.settings.update(changes)
        if "budget_kb" in changes:
            self.controller.set_budget(int(changes["budget_kb"] * 1024))
        if "profile" in changes:
            self.mapper.set_profile(self.profiles[changes["profile"]])
        if changes.get("input") is False:
            self.mapper.release_all()
        self._sync_audio()
        self._send_info()
        if self.save:
            SETTINGS_PATH.write_text(json.dumps(self.settings, indent=2), encoding="utf-8")

    def stop(self):
        self.stopping = True
        with self.wake:
            self.generation += 1
            if self.listener:
                self.listener.close()
            self._drop()
            self.wake.notify_all()
        self.mapper.close()
        self.capture.stop()
        self.audio.stop()
        for thread in [self.capture, self.audio, *self.threads]:
            thread.join(3)

    def _drop(self):
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _connect_once(self):
        if self.mode == "listen":
            self.state = "waiting"
            try:
                sock, address = self.listener.accept()
            except socket.timeout:
                return None
            if not is_local_peer(address[0]):
                sock.close()
                self.message = f"refused {address[0]}: not a local address"
                return None
            return sock
        self.state = "connecting"
        try:
            return socket.create_connection((self.settings["psp_ip"], self.settings["port"]), timeout=2)
        except OSError as error:
            self.message = f"PSP not reachable yet ({error.strerror or error})"
            with self.wake:
                self.wake.wait(0.7)
            return None

    def _run(self):
        while not self.stopping:
            generation = self.generation
            if self.mode == "idle":
                self.state = "idle"
                with self.wake:
                    if self.generation == generation:
                        self.wake.wait(1)
                continue
            try:
                sock = self._connect_once()
            except (OSError, AttributeError):
                time.sleep(0.05)
                continue
            if sock is None:
                continue
            with self.wake:
                if self.generation != generation:
                    sock.close()
                    continue
                self.sock = sock
            try:
                self._session(sock)
            finally:
                self.mapper.release_all()
                self.audio.set_enabled(False)
                self.capture.pause()
                with self.wake:
                    self.sock = None
                sock.close()
                self.state = "idle"
                self._reset_stats()

    def _reset_stats(self):
        self.acked = self.sent = 0
        self.fps = self.kbps = 0.0
        self.rtt = None
        self.last_input = self.last_packet = 0.0
        self.pad = (0, 128, 128)
        self.last_size = 0
        self.last_quality = 62
        self.psp_caps = 0
        self.encoder.reset()

    def _sync_audio(self):
        self.audio.set_enabled(self.state == "streaming" and self.settings["audio"] and self.psp_audio)

    def _send_info(self):
        label = self.profiles[self.settings["profile"]].get("label", self.settings["profile"])
        audio = self.settings["audio"] and self.psp_audio
        self.control.append(P.pack(P.INFO, bytes([audio]) + label.encode("ascii", "replace")[:40]))
        self._notify()

    def _session(self, sock):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 48 * 1024)
        sock.settimeout(DEAD_AFTER)
        self._reset_stats()
        self.control.clear()
        self.peer, self.message, self.psp_audio = sock.getpeername()[0], "", True
        self.started = self.last_packet = time.monotonic()
        self.state = "streaming"
        self.sessions += 1
        self._sync_audio()
        self._send_info()
        self.capture.resume()
        self.alive = True
        receiver = threading.Thread(target=self._receive, args=(sock,), daemon=True, name="receive")
        receiver.start()
        try:
            self._send_loop(sock)
        except OSError as error:
            self.message = self.message or f"connection lost ({error.strerror or error})"
        finally:
            self.alive = False
            self._drop()
            receiver.join(2)

    def _send_loop(self, sock):
        """The only writer. Sound and control first, then smart 480x272 full/delta/refinement frames."""
        due, ping_at, sent_in_window, bytes_in_window, window = 0.0, 0.0, 0, 0, time.monotonic()
        last_fid = -1
        while self.alive and not self.stopping:
            now = time.monotonic()
            batch = []
            if now >= ping_at:
                batch.append(P.pack(P.PING, P.TS.pack(int(now * 1000) & 0xFFFFFFFF)))
                ping_at = now + 1
            while self.control:
                batch.append(self.control.popleft())
            while self.audio.chunks:
                batch.append(P.pack(P.AUDIO_PCM, self.audio.chunks.popleft()))
            frame = self.capture.frame
            in_flight = (self.sent - self.acked) & 0xFFFF
            allow_refine = (frame is not None and not self.encoder.refined and in_flight == 0 and now >= due + 0.06)
            if frame and now >= due and in_flight < MAX_IN_FLIGHT and (frame[0] != last_fid or allow_refine):
                last_fid = frame[0]
                encoded = self.encoder.encode_next(
                    frame[1],
                    allow_rect=bool(self.psp_caps & P.CAP_VIDEO_RECT),
                    congested=(in_flight >= 2),
                )
                if encoded is not None:
                    kind, payload, quality, tag = encoded
                    self.sent += 1
                    batch.append(P.pack(kind, payload, seq=self.sent))
                    self.last_size = len(payload)
                    self.last_quality = quality
                    interval = self.controller.min_interval(len(payload), self.settings["fps"])
                    due = max(due + interval, now)
                    sent_in_window += 1
                    self.totals["frames"] += 1
                    if tag == "rect":
                        self.totals["delta_frames"] += 1
                    elif tag == "refine":
                        self.totals["refined_frames"] += 1
                else:
                    due = now + 1.0 / max(self.settings["fps"], 30)
            if batch:
                data = b"".join(batch)
                sock.sendall(data)
                bytes_in_window += len(data)
                self.totals["bytes"] += len(data)
            if now - window >= 1:
                self.fps, self.kbps = sent_in_window / (now - window), bytes_in_window / 1024 / (now - window)
                sent_in_window, bytes_in_window, window = 0, 0, now
            if now - self.last_packet > DEAD_AFTER:
                raise OSError("no packets from the PSP")
            if not batch:
                wait = due - time.monotonic() if in_flight < MAX_IN_FLIGHT and frame else 0.012
                with self.wake:
                    if not self.control and not self.audio.chunks and wait > 0:
                        self.wake.wait(min(wait, 0.025))

    def _receive(self, sock):
        parser = P.Parser()
        try:
            while self.alive:
                data = sock.recv(4096)
                if not data:
                    self.message = "the PSP closed the connection"
                    break
                for kind, flags, extra, _seq, payload in parser.feed(data):
                    self._handle(kind, flags, extra, payload)
        except (OSError, P.ProtocolError) as error:
            if self.alive:
                self.message = str(error)
        finally:
            self.alive = False
            self.mapper.release_all()
            self._notify()

    def _handle(self, kind, flags, extra, payload):
        now = self.last_packet = time.monotonic()
        if kind == P.INPUT_STATE and len(payload) == P.INPUT.size:
            buttons, lx, ly, _ts = P.INPUT.unpack(payload)
            self.totals["inputs"] += 1
            self.last_input, self.pad = now, (buttons, lx, ly)
            if self.settings["input"]:
                self.mapper.update(buttons, lx, ly)
            if flags & P.FLAG_ACK and (self.sent - extra) & 0xFFFF <= MAX_IN_FLIGHT and extra != self.acked:
                self.acked = extra
                self._notify()
        elif kind == P.PING:
            self.control.append(P.pack(P.PONG, payload))
            self._notify()
        elif kind == P.PONG and len(payload) == 4:
            self.rtt = (int(now * 1000) - P.TS.unpack(payload)[0]) & 0xFFFFFFFF
        elif kind == P.CONTROL and len(payload) == 2:
            if payload[0] == P.CTRL_AUDIO:
                self.psp_audio = bool(payload[1])
                self._sync_audio()
                self._send_info()
            elif payload[0] == P.CTRL_CAPS:
                self.psp_caps = int(payload[1])
                self._notify()
            elif payload[0] == P.CTRL_BYE:
                self.message = "the PSP ended the stream"
                self.alive = False

    def _input_loop(self):
        last = time.monotonic()
        while not self.stopping:
            time.sleep(1 / 120)
            now = time.monotonic()
            if self.state == "streaming" and self.settings["input"]:
                if self.last_input and now - self.last_input > RELEASE_AFTER:
                    self.mapper.release_all()
                else:
                    self.mapper.tick(min(now - last, 0.05))
            last = now

    def status(self):
        streaming = self.state == "streaming"
        return {
            "mode": self.mode, "state": self.state, "peer": self.peer if streaming else "",
            "message": self.message, "seconds": round(time.monotonic() - self.started, 1) if streaming else 0,
            "fps": round(self.fps, 1), "kbps": round(self.kbps, 1), "rtt_ms": self.rtt,
            "quality": self.last_quality if streaming else round(self.controller.quality),
            "frame_bytes": self.last_size, "delta_mode": bool(self.psp_caps & P.CAP_VIDEO_RECT),
            "in_flight": (self.sent - self.acked) & 0xFFFF,
            "capture": self.capture.status, "capture_fps": round(self.capture.fps, 1),
            "capture_ms": round(self.capture.grab_ms, 1),
            "audio": self.audio.status, "audio_muted_on_psp": not self.psp_audio,
            "pad": {"buttons": self.pad[0], "lx": self.pad[1], "ly": self.pad[2]},
            "held": sorted(self.mapper.counts), "input_backend": self.mapper.backend.name,
            "input_error": self.mapper.pad_error or self.mapper.backend.note, "input_blocked": self.mapper.backend.blocked,
            "sessions": self.sessions, "totals": dict(self.totals), "settings": dict(self.settings),
        }

"""Local control page. Loopback only; the Host check and the custom header keep other web sites out."""
import http.server
import json
import pathlib
import socket
import sys
import threading

import capture

PAGE = pathlib.Path(__file__).with_name("index.html")


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"      # on Windows it would let two programs share the port
    daemon_threads = True

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    streamer = quit_event = None

    def log_message(self, *_args):
        pass

    def _reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _trusted(self):
        host = self.headers.get("Host", "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._trusted():
            return self._reply(403, {"error": "local access only"})
        if self.path == "/":
            return self._reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/status":
            return self._reply(200, self.streamer.status())
        if self.path == "/api/sources":
            return self._reply(200, {
                "monitors": [{"id": f"monitor:{i}", "size": [r[2] - r[0], r[3] - r[1]]}
                             for i, r in enumerate(capture.monitors())],
                "backends": list(capture.BACKENDS),
                "windows": [{"id": f"window:{h}", "title": t} for h, t in capture.windows()],
                "profiles": [{"id": k, "label": v.get("label", k)} for k, v in self.streamer.profiles.items()]})
        self._reply(404, {"error": "not found"})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size) if 0 <= size <= 65536 else b""
        if not self._trusted() or self.headers.get("X-PSPStream") != "1":
            self.close_connection = True
            return self._reply(403, {"error": "local access only"})
        try:
            data = json.loads(body or b"{}")
            if self.path == "/api/settings":
                self.streamer.update_settings(data)
            elif self.path == "/api/mode":
                self.streamer.set_mode({"auto": "auto", "connect": "connect", "listen": "listen"}.get(data.get("mode"), "idle"))
            elif self.path == "/api/quit":
                self.quit_event.set()
            else:
                return self._reply(404, {"error": "not found"})
            self._reply(200, self.streamer.status())
        except (ValueError, TypeError, AttributeError, RuntimeError) as error:
            self._reply(400, {"error": str(error)})


def serve(streamer, port, quit_event):
    handler = type("BoundHandler", (Handler,), {"streamer": streamer, "quit_event": quit_event})
    try:
        server = Server(("127.0.0.1", port), handler)
    except OSError as error:
        raise RuntimeError(f"Port {port} for the control page is not free ({error.strerror}). "
                           "Is the streamer already running? Otherwise choose another port with --web-port.") from None
    threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
    return server

"""PSP2000 PC Streamer, host side. See --help."""
import argparse
import ctypes
import json
import signal
import sys
import threading
import webbrowser

import capture
import streamer as S
import web
from input_map import DryRunBackend, load_profiles, system_backend


def parse(argv=None):
    ap = argparse.ArgumentParser(prog="PSPStreamer", description="Stream this desktop to a PSP-2000.")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--connect", metavar="PSP_IP", help="connect out to a PSP that shows this address (no firewall rule)")
    how.add_argument("--listen", action="store_true", help="wait for the PSP to connect to this PC")
    ap.add_argument("--bind", default="0.0.0.0", help="address for --listen (127.0.0.1 = this PC only)")
    ap.add_argument("--port", type=int, help="stream port, default 12580")
    ap.add_argument("--web-port", type=int, default=12581, help="control page port, default 12581")
    ap.add_argument("--source", help="monitor:0, monitor:1 ... or window:HANDLE")
    ap.add_argument("--backend", choices=list(capture.BACKENDS))
    ap.add_argument("--fps", type=int)
    ap.add_argument("--budget-kb", type=float, help="target JPEG size, 6 to 25")
    ap.add_argument("--profile", help="input profile name from profiles.json")
    ap.add_argument("--no-audio", dest="audio", action="store_false", default=None)
    ap.add_argument("--dry-input", action="store_true", help="show PSP input on the page but inject nothing")
    ap.add_argument("--no-save", action="store_true", help="ignore and do not write settings.json")
    ap.add_argument("--open", action="store_true", help="open the control page in the browser")
    return ap.parse_args(argv)


def main():
    args = parse()
    capture.set_dpi_aware()
    profiles = load_profiles()
    settings = {}
    if not args.no_save and S.SETTINGS_PATH.exists():
        try:
            settings = S.check_settings(json.loads(S.SETTINGS_PATH.read_text(encoding="utf-8")), profiles)
        except (ValueError, AttributeError) as error:
            print(f"settings.json ignored: {error}")
    overrides = {"psp_ip": args.connect, "port": args.port, "source": args.source, "backend": args.backend,
                 "fps": args.fps, "budget_kb": args.budget_kb, "profile": args.profile, "audio": args.audio}
    settings.update(S.check_settings({k: v for k, v in overrides.items() if v is not None}, profiles))

    host = S.Streamer(settings, profiles, DryRunBackend() if args.dry_input else system_backend(),
                      save=not args.no_save)
    quit_event = threading.Event()
    server = web.serve(host, args.web_port, quit_event)
    winmm = ctypes.WinDLL("winmm") if sys.platform == "win32" else None
    if winmm:
        winmm.timeBeginPeriod(1)                # otherwise sleeps are 15.6 ms steps and 30 fps stutters
    host.start()
    try:
        if args.connect:
            host.set_mode("connect")
        elif args.listen:
            host.set_mode("listen", args.bind)
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            if hasattr(signal, name):           # SIGBREAK exists on Windows only
                signal.signal(getattr(signal, name), lambda *_: quit_event.set())
        url = f"http://127.0.0.1:{args.web_port}"
        print(f"PSP2000 PC Streamer\n  Control page: {url}\n  Close this window or press Ctrl+C to stop.", flush=True)
        if args.open:
            webbrowser.open(url)
        while not quit_event.wait(0.5):         # short waits keep Ctrl+C responsive on Windows
            pass
    finally:
        host.stop()                             # releases every held key first
        server.shutdown()
        if winmm:
            winmm.timeEndPeriod(1)
    print("Stopped.", flush=True)


def cli():
    try:
        main()
    except (RuntimeError, ValueError) as error:
        sys.exit(f"ERROR: {error}")


if __name__ == "__main__":
    cli()

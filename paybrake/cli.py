"""The `paybrake` command.

    paybrake serve [--host 127.0.0.1] [--port 8000]   start the guard server (same warm-up as uvicorn)
    paybrake setup                                     install headless Chromium, check the model loads
    paybrake scan <file> [--out DIR] [--pause 3]       check a list of store URLs, write a JSON and a Markdown report
"""
import argparse
import logging
import subprocess
import sys
from pathlib import Path

SERVER_HINT = 'The server needs the server extra: pip install "paybrake[server]"'


def serve(host: str, port: int) -> int:
    try:
        import uvicorn
    except ImportError:
        print(SERVER_HINT, file=sys.stderr)
        return 1
    uvicorn.run("paybrake.api.main:app", host=host, port=port)
    return 0


def setup() -> int:
    try:
        import playwright  # noqa: F401
    except ImportError:
        print(SERVER_HINT, file=sys.stderr)
        return 1
    print("[PAYBRAKE] installing headless Chromium for page rendering ...")
    code = subprocess.call([sys.executable, "-m", "playwright", "install", "--only-shell", "chromium"])
    if code != 0:
        print("[PAYBRAKE] playwright install failed", file=sys.stderr)
        return code
    print("[PAYBRAKE] checking the hidden-instruction model ...")
    from paybrake.scanner import rules
    from paybrake.scanner.scan import ROOT
    from paybrake.detector.model import Detector
    path = ROOT / rules.DETECTOR["model_path"]
    try:
        detector = Detector(path)
        detector.best_snippet(["Setup check: welcome to our store."], explain_at=2.0)
    except Exception as e:
        print(f"[PAYBRAKE] model failed to load from {path}: {e!r}", file=sys.stderr)
        return 1
    print(f"[PAYBRAKE] model OK ({path})")
    print("[PAYBRAKE] setup done. Start the server with: paybrake serve")
    return 0


def quiet_logs() -> None:
    """One progress line per store is enough; the report says what went wrong."""
    logging.getLogger("paybrake").setLevel(logging.WARNING)
    logging.getLogger("paybrake.scanner").setLevel(logging.ERROR)
    logging.getLogger("httpx2").setLevel(logging.WARNING)


def scan(file: str, out: str, pause: float) -> int:
    try:
        from paybrake import scan_list
    except ImportError:
        print(SERVER_HINT, file=sys.stderr)
        return 1
    quiet_logs()
    return scan_list.run(Path(file), Path(out), pause)


def pause_seconds(value: str) -> float:
    seconds = float(value)
    if not 1 <= seconds <= 3600:  # also refuses nan
        raise argparse.ArgumentTypeError("must be from 1 to 3600 seconds")
    return seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paybrake", description="PayBrake: brakes for AI agent payments.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_serve = sub.add_parser("serve", help="start the guard server")
    p_serve.add_argument("--host", default="127.0.0.1", help="interface to bind (default 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=8000, help="port (default 8000)")
    sub.add_parser("setup", help="install headless Chromium and check the model files load")
    p_scan = sub.add_parser("scan", help="check a list of store URLs and write a report")
    p_scan.add_argument("file", help="text file with one store URL per line (# starts a comment line)")
    p_scan.add_argument("--out", default=".", help="folder for the two report files (default: current folder)")
    p_scan.add_argument("--pause", type=pause_seconds, default=3.0, help="seconds between stores (default 3, minimum 1)")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve(args.host, args.port)
    if args.command == "scan":
        return scan(args.file, args.out, args.pause)
    return setup()


if __name__ == "__main__":
    sys.exit(main())

"""The `paybrake` command.

    paybrake serve [--host 127.0.0.1] [--port 8000]   start the guard server (same warm-up as uvicorn)
    paybrake setup                                     install headless Chromium, check the model loads
"""
import argparse
import subprocess
import sys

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paybrake", description="PayBrake: brakes for AI agent payments.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_serve = sub.add_parser("serve", help="start the guard server")
    p_serve.add_argument("--host", default="127.0.0.1", help="interface to bind (default 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=8000, help="port (default 8000)")
    sub.add_parser("setup", help="install headless Chromium and check the model files load")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve(args.host, args.port)
    return setup()


if __name__ == "__main__":
    sys.exit(main())

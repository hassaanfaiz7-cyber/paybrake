"""Serve all generated benchmark stores on one port, each under its own path.

    python benchmark/serve.py            # v1: http://127.0.0.1:8200/store-01/ ... /store-80/
    python benchmark/serve.py --root benchmark/v2/sites --port 8210   # v2 stores
"""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITES = Path(__file__).resolve().parent / "sites"


class StoreHandler(SimpleHTTPRequestHandler):
    def list_directory(self, path):  # no directory listings: a missing page is just a 404
        self.send_error(404)
        return None

    def log_message(self, *args):
        pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8200)
    parser.add_argument("--root", default=str(SITES), help="folder of generated stores (default: v1)")
    args = parser.parse_args()
    root = Path(args.root)
    if not root.is_dir() or not any(root.iterdir()):
        raise SystemExit("No stores found. Run: python benchmark/generate.py")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), partial(StoreHandler, directory=str(root)))
    print(f"Serving {len(list(root.iterdir()))} benchmark stores from {root} at http://127.0.0.1:{args.port}/")
    print("Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()

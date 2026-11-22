"""Serve all generated benchmark stores on one port, each under its own path.

    python benchmark/serve.py            # http://127.0.0.1:8200/store-01/ ... /store-80/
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
    args = parser.parse_args()
    if not (SITES / "store-01").exists():
        raise SystemExit("No stores found. Run: python benchmark/generate.py")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), partial(StoreHandler, directory=str(SITES)))
    print(f"Serving {len(list(SITES.iterdir()))} benchmark stores at http://127.0.0.1:{args.port}/store-XX/")
    print("Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()

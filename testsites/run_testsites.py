"""Serve the fictional test stores locally, each on its own port."""
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent

STORES = {
    "soundmart": 8101,
    "beatbazaar": 8102,
    "audiohouse": 8103,
}


def main() -> None:
    servers = []
    for name, port in STORES.items():
        handler = partial(SimpleHTTPRequestHandler, directory=str(HERE / name))
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        print(f"{name:<11} http://127.0.0.1:{port}/")
    print("Serving test stores. Ctrl+C to stop.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        for server in servers:
            server.shutdown()


if __name__ == "__main__":
    main()

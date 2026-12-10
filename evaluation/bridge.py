"""Host-loopback TCP to the existing project-private Milvus Unix socket only."""

import argparse
import selectors
import socket
import socketserver
from pathlib import Path
from backend.config import ROOT


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.connect(self.server.unix_path)
            with selectors.DefaultSelector() as selector:
                selector.register(self.request, selectors.EVENT_READ, upstream)
                selector.register(upstream, selectors.EVENT_READ, self.request)
                while True:
                    for key, _ in selector.select(timeout=30):
                        block = key.fileobj.recv(65536)
                        if not block:
                            return
                        key.data.sendall(block)
        except (OSError, ConnectionError):
            return
        finally:
            upstream.close()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=19742)
    args = parser.parse_args()
    path = (ROOT / "runtime/milvus-rpc.sock").resolve()
    if not path.is_relative_to((ROOT / "runtime").resolve()) or not path.is_socket():
        raise ValueError("Missing project-owned Milvus socket")
    with Server(("127.0.0.1", args.port), Handler) as server:
        server.unix_path = str(path)
        server.serve_forever()


if __name__ == "__main__":
    main()

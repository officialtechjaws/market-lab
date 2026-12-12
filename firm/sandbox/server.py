"""Sandbox service for Docker: listens on a Unix socket on a shared volume and runs each job with runner.run_job.

The container it runs in has `network_mode: none`, no env_file (so no secrets), a read-only root filesystem and
cgroup memory/pids limits; the API container reaches it only through the socket. Protocol per connection:
8-byte big-endian length + pickled job (from the trusted API)  ->  8-byte length + JSON result."""
from __future__ import annotations

import json
import os
import pickle
import socketserver
import struct
from pathlib import Path

from firm.sandbox.runner import run_local

SOCKET = Path(os.environ.get("SANDBOX_SOCKET", "/run/sandbox/sandbox.sock"))


def _read(sock, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(min(1 << 20, n - len(buf)))
        if not chunk:
            raise ConnectionError("client closed the connection")
        buf += chunk
    return buf


class Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        (n,) = struct.unpack(">Q", _read(self.request, 8))
        if n > 512 * 1024 * 1024:
            raise ValueError("job too large")
        job = pickle.loads(_read(self.request, n))
        timeout = float(job.pop("_timeout", 120))
        mem = int(job.pop("_mem_mb", 2048))
        out = json.dumps(run_local(job, timeout, mem)).encode()
        self.request.sendall(struct.pack(">Q", len(out)) + out)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main() -> None:
    SOCKET.parent.mkdir(parents=True, exist_ok=True)
    if SOCKET.exists():
        SOCKET.unlink()
    with Server(str(SOCKET), Handler) as srv:
        os.chmod(SOCKET, 0o660)
        print(f"sandbox listening on {SOCKET}", flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    main()

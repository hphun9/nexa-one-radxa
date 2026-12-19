"""One-way setup via the paired driver. Never print peer data or credentials."""

import os
import re
import socket
import sys
import time
from contextlib import contextmanager
from pathlib import Path

STATUS = b"\nNEXA_CMD:ALPHA_STATUS\n"
RESULTS = (b"READY", b"STAGED", b"SAVED", b"CLOSED")


def exchange(port, data):
    if port.write(data) != len(data):
        return b"CLOSED"
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        line = port.read_until(size=128)
        for state in RESULTS:
            if line == b"NEXA_RESP:ALPHA " + state + b"\n":
                return state
    return b"CLOSED"


def dispatch(port, data):
    if data == b"STATUS":
        return exchange(port, STATUS)
    if not re.fullmatch(rb"sk-[a-zA-Z0-9_-]{29,316}", data):
        return b"INVALID"
    if exchange(port, STATUS) != b"READY":
        return b"CLOSED"
    return exchange(port, b"\nNEXA_CMD:ALPHA_IMPORT " + data + b"\n")


def address():
    directory = Path("/run/user") / str(os.getuid()) / "nexa-view"
    st = directory.stat()
    if (
        directory.resolve() != directory
        or st.st_uid != os.getuid()
        or st.st_mode & 0o077
    ):
        raise PermissionError("private service directory required")
    return directory / "alpha.sock"


def serve(listener, port):
    try:
        peer, _ = listener.accept()
    except BlockingIOError:
        return
    with peer:
        peer.settimeout(0.25)
        try:
            data = peer.recv(320)
        except OSError:
            return
        result = dispatch(port, data)
        try:
            peer.sendall(result)
        except OSError:
            pass


@contextmanager
def channel(enabled):
    if not enabled:
        yield None
        return
    path = address()
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        path.unlink(missing_ok=True)
        listener.bind(str(path))
        try:
            listener.listen(2)
            listener.setblocking(False)
            yield lambda port: serve(listener, port)
        finally:
            path.unlink(missing_ok=True)


def client(data):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
        peer.settimeout(6)
        peer.connect(str(address()))
        peer.sendall(data)
        result = peer.recv(32)
        return result if result in RESULTS else b"CLOSED"


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.argv[1:] == ["--status"]:
        request = b"STATUS"
    elif sys.argv[1:] == ["--stdin"] and not sys.stdin.isatty():
        request = sys.stdin.buffer.read(320)
        if not re.fullmatch(rb"sk-[a-zA-Z0-9_-]{29,316}", request):
            raise SystemExit("INVALID")
    else:
        raise SystemExit("Use --status or a private pipe with --stdin")
    try:
        print(client(request).decode("ascii"))
    except OSError:
        raise SystemExit("Unavailable") from None

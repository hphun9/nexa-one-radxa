"""NEXA USB display and input for a private desktop. Never interpret the peer's data as commands."""

import argparse
import base64
import logging
import os
import re
import time
import zlib

import serial
from PIL import Image, ImageChops, ImageGrab, ImageOps
from serial.tools import list_ports

SIZE = (480, 320)
SIZE_BYTES = 480 * 320 * 2
CHUNK = 1920
LOG = logging.getLogger("nexa-view")


def viewport(session):
    return (320, 480) if session & (1 << 30) else SIZE


def panel_image(image, session, pocket):
    size = viewport(session)
    if pocket:
        if image.size != (480, 480):
            raise OSError("Wrong private geometry")
        return image.crop((0, 0, *size)).convert("RGB")
    return ImageOps.pad(image.convert("RGB"), size, method=Image.Resampling.BILINEAR)


def fit(image):
    return ImageOps.pad(image.convert("RGB"), SIZE, method=Image.Resampling.BILINEAR)


def rgb565(image):
    """Use Pillow's native loops to pack little-endian RGB565 without numpy."""
    r, g, b = image.split()
    lo = ImageChops.add(g.point(lambda x: (x & 28) << 3), b.point(lambda x: x >> 3))
    hi = ImageChops.add(r.point(lambda x: x & 248), g.point(lambda x: x >> 5))
    return Image.merge("LA", (lo, hi)).tobytes()


def packet(session, frame, pixels):
    if len(pixels) != SIZE_BYTES or not (
        0 < session <= 0xFFFFFFFF and 0 < frame <= 0xFFFFFFFF
    ):
        raise ValueError("invalid RGB565 frame or sequence")
    data = zlib.compress(pixels, 2)
    yield f"MXB {session} {frame} {len(data)}\n".encode("ascii")
    for i in range(0, len(data), CHUNK):
        yield b"MXD " + base64.b64encode(data[i : i + CHUNK]) + b"\n"
    yield f"MXE {frame}\n".encode("ascii")


def parse(line):
    m = re.fullmatch(rb"NEXA_RESP:VIEW 1 ([0-9]{1,10}) ([0-9]{1,10})\r?\n?", line)
    if not m:
        return None
    pair = tuple(map(int, m.groups()))
    return pair if max(pair) <= 0xFFFFFFFF else None


def open_display(identity):
    ports = [
        p
        for p in list_ports.comports()
        if p.vid == 0x303A
        and p.pid == 0x1001
        and p.serial_number
        and p.serial_number.lower() == identity.lower()
    ]
    if len(ports) != 1:
        return None
    port = serial.Serial(None, 460800, timeout=0.15, write_timeout=2, exclusive=True)
    port.port = ports[0].device
    port.dtr = port.rts = False
    port.open()
    port.reset_input_buffer()
    return port


def send(port, line):
    if port.write(line) != len(line):
        raise OSError("short USB write")


def parse_touch(line, session):
    fields = re.fullmatch(
        rb"NEXA_RESP:TOUCH ([0-9]{1,10}) ([CRDS]) ([0-9]{1,3}) ([0-9]{1,3}) ([0-9]{1,3}) ([0-9]{1,3})\r?\n?",
        line,
    )
    if not session or not fields or int(fields[1]) != session:
        return None
    x, y, u, v = map(int, fields.groups()[2:])
    width, height = viewport(session)
    if max(x, u) < width and max(y, v) < height:
        return fields[2].decode("ascii"), x, y, u, v
    return None


class Pointer:
    def __init__(self):
        from Xlib import display
        from Xlib.ext import xtest

        self.x = display.Display(":91")
        root = self.x.screen()
        if (
            root.width_in_pixels,
            root.height_in_pixels,
        ) != (480, 480) or not self.x.has_extension("XTEST"):
            raise RuntimeError("Wrong private display")
        self.fake = xtest.fake_input
        self.root = root.root
        self.request = self.x.intern_atom("_NEXA_WIDTH")
        self.ready = self.x.intern_atom("_NEXA_READY")
        self.width = None
        self.pulse = self.x.intern_atom("_NEXA_PULSE")

    def heartbeat(self, active):
        from Xlib import Xatom

        tick = int(time.monotonic()) if active else 0
        self.root.change_property(
            self.pulse, Xatom.CARDINAL, 32, [tick >> 32, tick & 0xFFFFFFFF]
        )
        self.x.flush()

    def layout(self, session):
        from Xlib import Xatom

        width = viewport(session)[0]
        if self.width == width:
            return
        self.root.change_property(self.request, Xatom.CARDINAL, 32, [width])
        self.x.flush()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            p = self.root.get_full_property(self.ready, Xatom.CARDINAL)
            if p and list(p.value) == [width]:
                self.width = width
                return
            time.sleep(0.03)
        raise OSError("Pocket resize timeout")

    def __call__(self, kind, x, y, u, v):
        from Xlib import X

        self.fake(self.x, X.MotionNotify, x=x, y=y)
        button = {"C": 1, "R": 3, "D": 1, "S": 4 if v > y else 5}[kind]
        for _ in range(min(6, 1 + abs(v - y) // 48) if kind == "S" else 1):
            self.fake(self.x, X.ButtonPress, button)
            try:
                if kind == "D":
                    for i in range(1, 9):
                        self.fake(
                            self.x,
                            X.MotionNotify,
                            x=x + (u - x) * i // 8,
                            y=y + (v - y) * i // 8,
                        )
            finally:
                self.fake(self.x, X.ButtonRelease, button)
        self.x.sync()


def receive(port, deadline, pointer=None, session=0):
    events = []
    while time.monotonic() < deadline:
        line = port.read_until(size=256)
        status = parse(line)
        if status is not None:
            if pointer and status[0] == session and status[1]:
                for event in events:
                    pointer(*event)
            return status
        event = parse_touch(line, session)
        if event and len(events) < 8:
            events.append(event)
    raise TimeoutError("no display acknowledgement")


def panel_reply(port, deadline, pointer, session):
    try:
        return receive(port, deadline, pointer, session)
    except TimeoutError:
        # Reopening the USB tty can reset Standard mid-render. Invalidate input
        # and wait on the same handle. SLEEP is a read-only status query: its
        # distinct reply fences late VIEW/TOUCH lines on the ordered link.
        if pointer is not None:
            pointer.heartbeat(False)
        LOG.warning("Panel reply delayed; keeping USB open")
        pending = b""
        while True:
            send(port, b"\nNEXA_CMD:SLEEP\n")
            until = time.monotonic() + 3
            while time.monotonic() < until:
                chunk = port.read_until(size=256)
                pending = (pending + chunk)[:256]
                if not chunk.endswith(b"\n"):
                    continue
                line, pending = pending, b""
                if re.fullmatch(
                    rb"NEXA_RESP:SLEEP ready=[01] slices=\d+ ms=\d+ gpio=\d+ timer=\d+ err=\d+ fault=[01]\r?\n",
                    line,
                ):
                    LOG.info("Panel synchronized on existing USB handle")
                    return None


def stream(port, capture, fps, limit=0, pointer=None, setup=None):
    """Stop-and-wait. No screen grab until the local panel opens a session."""
    session = 0
    previous = None
    sent = 0
    refreshed = 0.0
    while not limit or sent < limit:
        started = time.monotonic()
        send(port, b"\nNEXA_CMD:VIEW\n")
        reply = panel_reply(port, started + 2, pointer, session)
        if reply is None:
            session, previous = 0, None
            continue
        session, last = reply
        if pointer is not None:
            pointer.heartbeat(bool(session))
        if not session:
            if setup is not None:
                setup(port)
            previous = None
            time.sleep(0.55)
            continue
        if pointer is not None:
            pointer.layout(session)
        pixels = rgb565(panel_image(capture(), session, pointer is not None))
        if previous != (session, last, pixels) or started - refreshed >= 1.7:
            frame = last % 0xFFFFFFFF + 1
            for line in packet(session, frame, pixels):
                send(port, line)
                if line.startswith(b"MXD "):
                    time.sleep(0.003)
            reply = panel_reply(port, time.monotonic() + 4, pointer, session)
            if reply is None:
                session, previous = 0, None
                continue
            if reply != (session, frame):
                previous = None
                time.sleep(0.15)
                continue
            previous = session, frame, pixels
            refreshed = time.monotonic()
            sent += 1
            if sent == 1 or sent % 50 == 0:
                LOG.info("Frames acknowledged: %d", sent)
        time.sleep(max(0, 1 / fps - (time.monotonic() - started)))
    return sent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pocket", action="store_true")
    parser.add_argument("--serial", default=os.getenv("NEXA_USB_SERIAL"))
    parser.add_argument("--display", default=os.getenv("DISPLAY", ""))
    parser.add_argument("--fps", type=int, choices=range(1, 13), default=6)
    args = parser.parse_args()
    if not args.serial or not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", args.display):
        parser.error("set NEXA_USB_SERIAL and a local X11 display")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.pocket and (
        args.display != ":91"
        or os.getenv("DISPLAY") != ":91"
        or os.getenv("NEXA_DISPLAY")
    ):
        parser.error("touch is restricted to the private Xvfb display")
    pointer = Pointer() if args.pocket else None
    LOG.info("Waiting for paired USB display")
    while True:
        try:
            port = open_display(args.serial)
            if port is not None:
                import alpha_link

                with (
                    port,
                    alpha_link.channel(
                        args.pocket and bool(os.getenv("RUNTIME_DIRECTORY"))
                    ) as setup,
                ):
                    stream(
                        port,
                        lambda: ImageGrab.grab(xdisplay=args.display),
                        args.fps,
                        pointer=pointer,
                        setup=setup,
                    )
        except (OSError, serial.SerialException) as exc:
            LOG.warning("Link paused: %s", type(exc).__name__)
        time.sleep(1)


if __name__ == "__main__":
    main()

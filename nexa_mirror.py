"""One-way NEXA USB display. Never interpret the peer's data as commands."""
import argparse
import base64
import logging
import os
import re
import time
import zlib

import serial
from serial.tools import list_ports
from PIL import Image, ImageChops, ImageGrab, ImageOps

SIZE = (480, 320)
SIZE_BYTES = 480 * 320 * 2
CHUNK = 1920
LOG = logging.getLogger('nexa-view')


def fit(image):
    return ImageOps.pad(image.convert('RGB'), SIZE, method=Image.Resampling.BILINEAR)


def rgb565(image):
    """Use Pillow's native loops to pack little-endian RGB565 without numpy."""
    r, g, b = image.split()
    lo = ImageChops.add(g.point(lambda x: (x & 28) << 3), b.point(lambda x: x >> 3))
    hi = ImageChops.add(r.point(lambda x: x & 248), g.point(lambda x: x >> 5))
    return Image.merge('LA', (lo, hi)).tobytes()


def packet(session, frame, pixels):
    if len(pixels) != SIZE_BYTES or not (0 < session <= 0xffffffff and 0 < frame <= 0xffffffff):
        raise ValueError('invalid RGB565 frame or sequence')
    data = zlib.compress(pixels, 2)
    yield f'MXB {session} {frame} {len(data)}\n'.encode('ascii')
    for i in range(0, len(data), CHUNK):
        yield b'MXD ' + base64.b64encode(data[i:i + CHUNK]) + b'\n'
    yield f'MXE {frame}\n'.encode('ascii')


def parse(line):
    m = re.fullmatch(rb'NEXA_RESP:VIEW 1 ([0-9]{1,10}) ([0-9]{1,10})\r?\n?', line)
    if not m:
        return None
    pair = tuple(map(int, m.groups()))
    return pair if max(pair) <= 0xffffffff else None


def open_display(identity):
    ports = [p for p in list_ports.comports() if p.vid == 0x303a and p.pid == 0x1001
             and p.serial_number and p.serial_number.lower() == identity.lower()]
    if len(ports) != 1:
        return None
    port = serial.Serial(None, 460800, timeout=.15, write_timeout=2, exclusive=True)
    port.port = ports[0].device
    port.dtr = port.rts = False
    port.open()
    port.reset_input_buffer()
    return port


def send(port, line):
    if port.write(line) != len(line):
        raise OSError('short USB write')


def receive(port, deadline):
    while time.monotonic() < deadline:
        status = parse(port.read_until(size=256))
        if status is not None:
            return status
    raise TimeoutError('no display acknowledgement')


def stream(port, capture, fps, limit=0):
    """Stop-and-wait. No screen grab until the local panel opens a session."""
    previous = None
    sent = 0
    refreshed = 0.0
    while not limit or sent < limit:
        started = time.monotonic()
        send(port, b'\nNEXA_CMD:VIEW\n')
        session, last = receive(port, started + 2)
        if not session:
            previous = None
            time.sleep(.55)
            continue
        pixels = rgb565(fit(capture()))
        if previous != (session, last, pixels) or started - refreshed >= 1.7:
            frame = last % 0xffffffff + 1
            for line in packet(session, frame, pixels):
                send(port, line)
            if receive(port, time.monotonic()+4) != (session, frame):
                previous = None
                time.sleep(.15)
                continue
            previous = session, frame, pixels
            refreshed = time.monotonic()
            sent += 1
            if sent == 1 or sent % 50 == 0:
                LOG.info('Frames acknowledged: %d', sent)
        time.sleep(max(0, 1/fps - (time.monotonic()-started)))
    return sent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', default=os.getenv('NEXA_USB_SERIAL'))
    parser.add_argument('--display', default=os.getenv('DISPLAY', ''))
    parser.add_argument('--fps', type=int, choices=range(1, 13), default=6)
    args = parser.parse_args()
    if not args.serial or not re.fullmatch(r':[0-9]+(?:\.[0-9]+)?', args.display):
        parser.error('set NEXA_USB_SERIAL and a local X11 display')
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    LOG.info('Waiting for paired USB display')
    while True:
        try:
            port = open_display(args.serial)
            if port is not None:
                with port:
                    stream(port, lambda: ImageGrab.grab(xdisplay=args.display), args.fps)
        except (OSError, serial.SerialException) as exc:
            LOG.warning('Link paused: %s', type(exc).__name__)
        time.sleep(1)


if __name__ == '__main__':
    main()

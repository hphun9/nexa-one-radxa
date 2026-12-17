"""Entrypoint for NEXA ONE Full Mode Radxa daemon."""
import argparse
import sys
from . import system_ops
from .device import usb_port
from .protocol import Session
from .transport import serve


def main():
    parser = argparse.ArgumentParser(description="NEXA ONE Full Mode Radxa Daemon")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serial", help="Explicit serial device path, e.g. /dev/ttyACM0")
    mode.add_argument("--usb-id", help="Native ESP32-S3 USB serial MAC, tracked across port renumbering")
    mode.add_argument("--stdio", action="store_true", help="Run NDJSON session over stdio")
    args = parser.parse_args()

    system_ops.sample_status()
    if args.serial or args.usb_id:
        try:
            if args.usb_id:
                serve(lambda: usb_port(args.usb_id)[0], allow_probe=True)
            else:
                serve(lambda: args.serial, allow_probe=True)
        except KeyboardInterrupt:
            print("Daemon stopped.", file=sys.stderr)
    else:
        session = Session(allow_probe=True)
        while block := sys.stdin.buffer.read1(512):
            for data in session.feed(block):
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            for ev in session.pop_events():
                sys.stdout.buffer.write(ev)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()

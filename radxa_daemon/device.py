"""Identify this LCD by its native ESP32-S3 USB Serial/JTAG ID."""
import re
from pathlib import Path


def usb_port(serial=None, tty_dir=Path("/sys/class/tty")):
    matches = []
    target = serial.lower() if serial else None
    for entry in sorted(tty_dir.glob("ttyACM*")):
        usb = entry / "device" / ".."
        try:
            if (usb / "idVendor").read_text().strip() != "303a":
                continue
            if (usb / "idProduct").read_text().strip() != "1001":
                continue
            uid = (usb / "serial").read_text().strip().lower()
        except OSError:
            continue
        if re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", uid) and (not target or uid == target):
            matches.append(("/dev/" + entry.name, uid))
    if len(matches) != 1:
        raise OSError(f"Expected one matching ESP USB Serial/JTAG device, found {len(matches)}")
    return matches[0]

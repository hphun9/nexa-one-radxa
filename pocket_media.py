"""Pocket media. Only explicit user actions may pair or receive a screen."""

import ipaddress
import json
import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path

TOOLS = Path.home() / ".local/lib/nexa-media-098"
A2DP = "0000110b-0000-1000-8000-00805f9b34fb"
MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")


def headset(dev):
    addr = str(dev.get("Address", ""))
    # Before service discovery, Classic headsets may report only their device class.
    candidate = not dev.get("Paired") and (int(dev.get("Class", 0)) & 0x1FFC) in (
        0x404,
        0x408,
        0x418,
    )
    if not MAC.fullmatch(addr) or (A2DP not in dev.get("UUIDs", []) and not candidate):
        return None
    name = str(dev.get("Alias") or "Audio")[:24]
    return (
        addr,
        "".join(c if c.isprintable() else "?" for c in name),
        bool(dev.get("Paired")),
        bool(dev.get("Connected")),
    )


def select_sink(addr, sinks):
    if not MAC.fullmatch(addr):
        raise ValueError("Invalid headset")
    target = addr.replace(":", "_")
    for sink in sinks:
        name = sink["name"]
        if not re.fullmatch(r"bluez_output\." + target + r"\.[0-9]+", name):
            continue
        props = sink["properties"]
        if (
            "a2dp"
            in str(
                props.get("api.bluez5.profile")
                or props.get("bluetooth.protocol")
                or props.get("device.profile.name")
            ).lower()
        ):
            return name
    return None


def inventory(scan=False):
    import dbus

    bus = dbus.SystemBus(private=True)
    manager = dbus.Interface(
        bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager"
    )
    devices = manager.GetManagedObjects(timeout=4)
    adapters = [
        path
        for path, props in devices.items()
        if props.get("org.bluez.Adapter1", {}).get("Powered")
    ]
    if len(adapters) != 1:
        raise OSError("Adapter off or ambiguous")
    if scan:
        adapter = dbus.Interface(
            bus.get_object("org.bluez", adapters[0]), "org.bluez.Adapter1"
        )
        adapter.SetDiscoveryFilter({"Transport": "bredr"}, timeout=4)
        adapter.StartDiscovery(timeout=4)
        try:
            time.sleep(8)
            devices = manager.GetManagedObjects(timeout=4)
        finally:
            adapter.StopDiscovery(timeout=4)
    result = []
    for entry in devices.values():
        dev = entry.get("org.bluez.Device1", {})
        if dev.get("Adapter") == adapters[0] and (item := headset(dev)):
            result.append(item)
    return sorted(result, key=lambda row: (not row[3], not row[2], row[1]))


def pactl(*args):
    tool = TOOLS / "pactl"
    return subprocess.run(
        [str(tool) if tool.is_file() else "/usr/bin/pactl", *args],
        capture_output=True,
        timeout=4,
        check=True,
        text=True,
    ).stdout.strip()


def connect_audio(addr):
    import dbus

    if not MAC.fullmatch(addr):
        raise ValueError("Invalid headset")
    _, _, paired, _ = next(item for item in inventory() if item[0] == addr)
    if not paired:
        subprocess.run(
            [
                "/usr/bin/bluetoothctl",
                "--agent",
                "NoInputNoOutput",
                "--timeout",
                "24",
                "pair",
                addr,
            ],
            capture_output=True,
            timeout=28,
            check=True,
        )
    bus = dbus.SystemBus(private=True)
    manager = dbus.Interface(
        bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager"
    )
    for _ in range(12):
        path = next(
            (
                path
                for path, props in manager.GetManagedObjects(timeout=4).items()
                if (item := headset(props.get("org.bluez.Device1", {})))
                and item[0] == addr
                and item[2]
            ),
            None,
        )
        if path:
            break
        time.sleep(0.5)
    if not path:
        raise OSError("A2DP profile unavailable")
    device = dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.Device1")
    try:
        device.ConnectProfile(A2DP, timeout=15)
    except dbus.DBusException as error:
        if error.get_dbus_name() not in (
            "org.bluez.Error.AlreadyConnected",
            "org.bluez.Error.InProgress",
        ):
            raise
    for _ in range(14):
        sink = select_sink(addr, json.loads(pactl("-f", "json", "list", "sinks")))
        if sink:
            pactl("set-default-sink", sink)
            if pactl("get-default-sink") == sink:
                return sink
            break
        time.sleep(0.5)
    raise OSError("Missing A2DP output")


SIDE = 480
CAPS = f"video/x-raw,format=RGB,width={SIDE},height={SIDE},pixel-aspect-ratio=1/1"
SCALE = f"videoconvert ! videoscale add-borders=true ! {CAPS}"
LAN = [
    ipaddress.ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
]


def local_stream(url):
    match = re.fullmatch(
        r"rtsp://([0-9.]+):([0-9]{1,5})(?:/[a-zA-Z0-9_./-]{0,80})?", url
    )
    if not match or not 1024 <= int(match[2]) <= 65535 or len(url) > 128:
        raise ValueError("RTSP address")
    if not any(ipaddress.IPv4Address(match[1]) in net for net in LAN):
        raise ValueError("LAN only")
    return url


def android_command(url, fd):
    return [
        "/usr/bin/gst-launch-1.0",
        "-q",
        "rtspsrc",
        "location=" + local_stream(url),
        "protocols=tcp",
        "tcp-timeout=8000000",
        "latency=120",
        "!",
        "application/x-rtp,media=video,encoding-name=H264",
        "!",
        "rtph264depay",
        "!",
        "h264parse",
        "!",
        "avdec_h264",
        "!",
        "videorate",
        "drop-only=true",
        "!",
        "video/x-raw,framerate=6/1",
        "!",
        *SCALE.split(),
        "!",
        "fdsink",
        f"fd={fd}",
        "sync=false",
    ]


def iphone_command(fd, config):
    return [
        str(TOOLS / "uxplay"),
        "-rc",
        f"/proc/self/fd/{config}",
        "-n",
        "NEXA Pocket",
        "-nh",
        "-as",
        "0",
        "-vsync",
        "no",
        "-s",
        "640x480",
        "-fps",
        "10",
        "-vd",
        "avdec_h264",
        "-vc",
        SCALE,
        "-vs",
        f"fdsink fd={fd}",
    ]


def read_frame(pipe):
    frame = pipe.read(SIDE * SIDE * 3)
    if len(frame) != SIDE * SIDE * 3:
        raise EOFError
    return frame


class Receiver:
    """One child, bounded latest RGB frame, no storage and no input channel."""

    def __init__(self, url=None):
        self.frame = None
        self.started = time.monotonic()
        self.last = 0
        self.code = ""
        self.done = threading.Event()
        reader, writer = os.pipe()
        config = None
        try:
            env = dict(os.environ, GST_DEBUG="0")
            inherited = [writer]
            if url is None:
                config = os.memfd_create("pocket-config")
                self.code = str(10000000 + secrets.randbelow(90000000))
                os.write(config, f"pw {self.code}\n".encode())
                os.lseek(config, 0, os.SEEK_SET)
                inherited.append(config)
                cmd = iphone_command(writer, config)
                env["LD_LIBRARY_PATH"] = str(TOOLS)
            else:
                cmd = android_command(url, writer)
            self.child = subprocess.Popen(
                cmd,
                env=env,
                pass_fds=tuple(inherited),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            os.close(reader)
            raise
        finally:
            os.close(writer)
            if config is not None:
                os.close(config)
        threading.Thread(target=self._pump, args=(reader,), daemon=True).start()

    def _pump(self, reader):
        try:
            with os.fdopen(reader, "rb") as pipe:
                while not self.done.is_set():
                    frame = read_frame(pipe)
                    if self.done.is_set():
                        break
                    self.last = time.monotonic()
                    self.frame = frame
        except (EOFError, OSError):
            pass
        finally:
            self.done.set()

    def expired(self):
        now = time.monotonic()
        return (
            self.done.is_set()
            or self.child.poll() is not None
            or now - (self.last or self.started)
            > (12 if self.last else 90 if self.code else 18)
        )

    def stop(self):
        self.done.set()
        self.code = ""
        self.child.terminate()
        try:
            self.child.wait(timeout=0.45)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(timeout=1)
        self.frame = None

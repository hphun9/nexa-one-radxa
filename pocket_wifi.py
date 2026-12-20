"""NetworkManager access point list and bounded interactive operations for Pocket."""

import re


def display_name(raw):
    return "".join(
        c if c.isprintable() else "?" for c in raw.decode("utf-8", "replace")
    )


def command(bssid):
    # Only the fixed nmcli operation is privileged, never the UI, a shell or a script.
    if bssid is None:
        args = ["rescan"]
    elif re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", bssid):
        args = ["connect", bssid]
    else:
        raise ValueError("invalid access point")
    return [
        "/usr/bin/systemd-run",
        "--user",
        "--pty",
        "--wait",
        "--collect",
        "--quiet",
        "--property=PartOf=nexa-view.service",
        "--property=UMask=0077",
        "--property=RuntimeMaxSec=150",
        "/usr/bin/env",
        "-i",
        "PATH=/usr/bin:/bin",
        "TERM=xterm-256color",
        "LANG=C.UTF-8",
        "/usr/bin/sudo",
        "-k",
        "--",
        "/usr/bin/nmcli",
        "--ask",
        "device",
        "wifi",
        *args,
        "ifname",
        "wlan0",
    ]


def networks():
    import gi

    gi.require_version("NM", "1.0")
    from gi.repository import NM

    client = NM.Client.new(None)
    dev = client.get_device_by_iface("wlan0")
    if not dev or not client.wireless_get_enabled():
        raise OSError("Wi-Fi unavailable")
    active = dev.get_active_access_point()
    result = []
    for ap in dev.get_access_points():
        raw = ap.get_ssid()
        if not raw or not raw.get_size() or not ap.get_bssid():
            continue
        locked = bool(
            int(ap.get_flags()) & 1 or ap.get_rsn_flags() or ap.get_wpa_flags()
        )
        result.append(
            (
                ap == active,
                ap.get_strength(),
                display_name(raw.get_data()),
                ap.get_bssid(),
                locked,
            )
        )
    return sorted(result, reverse=True)

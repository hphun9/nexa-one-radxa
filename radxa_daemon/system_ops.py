"""System telemetry, tasks/services/projects inspection, and file operations on Radxa."""
import os
import platform
import re
import shutil
import socket
import subprocess
from pathlib import Path

try:
    import psutil
except ImportError:  # Allows running tests cleanly on dev hosts without psutil
    psutil = None


ALLOWED_USER_SERVICES = ("nexa.service", "pipewire.service", "wireplumber.service")


def _read_ip(iface_name):
    if psutil is not None:
        try:
            addrs = psutil.net_if_addrs()
            if iface_name in addrs:
                for addr in addrs[iface_name]:
                    if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                        return addr.address
            for name, list_addr in addrs.items():
                if name == "lo":
                    continue
                for addr in list_addr:
                    if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                        return addr.address
        except OSError:
            pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.1)
            sock.connect(("10.255.255.255", 1))
            return sock.getsockname()[0]
    except OSError:
        return ""


def _read_uptime_s():
    try:
        raw = Path("/proc/uptime").read_text().split()[0]
        return int(float(raw))
    except (OSError, ValueError, IndexError):
        return 0


def _sysfs_link(root=Path("/sys/class/net")):
    """Report local link state even when netlink sockets are unavailable."""
    try:
        links = sorted(path for path in root.iterdir() if path.name != "lo")
    except OSError:
        return "unknown"
    known = False
    for path in links:
        try:
            state = (path / "operstate").read_text().strip()
        except OSError:
            continue
        if state == "up":
            return path.name
        known |= state == "down"
    return "down" if known else "unknown"


def sample_status():
    temp = None
    for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            if (zone / "type").read_text().strip() in ("soc-thermal", "cpu-thermal"):
                temp = round(int((zone / "temp").read_text()) / 1000, 1)
                break
        except (ValueError, OSError):
            continue

    disk = shutil.disk_usage("/")
    disk_pct = round(100.0 * disk.used / disk.total, 1) if disk.total else 0.0

    cpu_pct = 0.0
    ram_pct = 0.0
    net = "unknown"

    if psutil is not None:
        cpu_pct = round(float(psutil.cpu_percent()), 1)
        ram_pct = round(float(psutil.virtual_memory().percent), 1)
        try:
            net = next((k for k, v in psutil.net_if_stats().items() if k != "lo" and v.isup), "down")
        except (OSError, RuntimeError):
            net = _sysfs_link()
    else:
        net = _sysfs_link()

    return {
        "cpu": cpu_pct,
        "ram": ram_pct,
        "temp": temp,
        "disk": disk_pct,
        "network": net,
        "ip": _read_ip(net),
        "uptime_s": _read_uptime_s(),
    }


def _fmt_uptime(sec):
    d, rem = divmod(max(0, int(sec)), 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d > 0:
        return f"{d}d {h}h {m}m"
    return f"{h}h {m}m"


def _svc_state(name, system=False):
    cmd = ["systemctl"] + ([] if system else ["--user"]) + ["is-active", name]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
        )
        out = (res.stdout or "").strip()
        return out if out else "inactive"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def tasks_info(view):
    v = (view or "overview").strip().lower()
    if v == "procs":
        lines = []
        if psutil is not None:
            procs = []
            for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
                try:
                    info = p.info
                    procs.append(
                        (
                            float(info.get("cpu_percent") or 0.0),
                            float(info.get("memory_percent") or 0.0),
                            int(info.get("pid") or 0),
                            (info.get("name") or "?")[:18],
                        )
                    )
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            procs.sort(key=lambda x: (x[0], x[1]), reverse=True)
            lines.append("PID    CPU%  MEM%  NAME")
            for cpu, mem, pid, name in procs[:8]:
                lines.append(f"{pid:<6} {cpu:>4.1f}  {mem:>4.1f}  {name}")
        else:
            lines.append("psutil unavailable on host")
        return {"tasks_view": "procs", "text": "\n".join(lines), "items": ""}

    if v == "services":
        rows = [
            ("nexa.service", "user", _svc_state("nexa.service", system=False)),
            ("ssh.service", "sys", _svc_state("ssh.service", system=True)),
            ("pipewire.service", "user", _svc_state("pipewire.service", system=False)),
            ("wireplumber.service", "user", _svc_state("wireplumber.service", system=False)),
        ]
        items = "\n".join(f"{n}|{scope}|{st}" for n, scope, st in rows)
        text = "\n".join(f"{n:<20} [{scope}] {st}" for n, scope, st in rows)
        return {"tasks_view": "services", "text": text, "items": items}

    if v == "projects":
        proj_root = Path.home() / "projects"
        items_list = []
        text_lines = []
        if proj_root.is_dir():
            dirs = sorted([d for d in proj_root.iterdir() if d.is_dir()], key=lambda p: p.name.lower())
            for d in dirs[:12]:
                branch = "dir"
                if (d / ".git").exists():
                    try:
                        res = subprocess.run(
                            ["git", "-C", str(d), "rev-parse", "--abbrev-ref", "HEAD"],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            text=True,
                            timeout=1.5,
                        )
                        b = (res.stdout or "").strip()
                        branch = b[:18] if b else "git"
                    except (OSError, subprocess.TimeoutExpired):
                        branch = "git"
                items_list.append(f"{d.name[:24]}|{branch}")
                text_lines.append(f"{d.name:<20} ({branch})")
        if not text_lines:
            text_lines.append(f"No projects in {proj_root}")
        return {"tasks_view": "projects", "text": "\n".join(text_lines), "items": "\n".join(items_list)}

    # Default: overview
    st = sample_status()
    host = socket.gethostname()
    kern = f"{platform.system()} {platform.release()}"[:40]
    try:
        la = os.getloadavg()
        load_str = f"{la[0]:.2f} {la[1]:.2f} {la[2]:.2f}"
    except (OSError, AttributeError):
        load_str = "n/a"

    codex_bin = shutil.which("codex") or str(Path.home() / ".local/bin/codex")
    codex_ok = Path(codex_bin).exists()
    auth_ok = (Path.home() / ".codex/auth.json").is_file()
    ip_str = st["ip"] or "offline"
    temp_str = f"{st['temp']:.1f} C" if st["temp"] is not None else "N/A"
    lines = [
        f"Host: {host} ({ip_str})",
        f"Kernel: {kern}",
        f"Uptime: {_fmt_uptime(st['uptime_s'])} | Load: {load_str}",
        f"CPU: {st['cpu']:.1f}% | RAM: {st['ram']:.1f}% | Temp: {temp_str}",
        f"Root Disk: {st['disk']:.1f}% | Net: {st['network']}",
        f"Codex: {'READY' if (codex_ok and auth_ok) else 'UNAVAILABLE'} (read-only)",
    ]
    return {"tasks_view": "overview", "text": "\n".join(lines), "items": ""}


def tasks_action(action, target):
    act = (action or "").strip()
    tgt = (target or "").strip()

    if act == "restart_svc":
        if tgt not in ALLOWED_USER_SERVICES:
            return {"tasks_view": "action", "text": f"Rejected service: {tgt}", "items": ""}
        if tgt == "nexa.service":
            subprocess.Popen(
                ["/bin/bash", "-c", "sleep 1 && systemctl --user restart nexa.service"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"tasks_view": "action", "text": "Scheduled nexa.service restart in 1s.", "items": ""}
        try:
            res = subprocess.run(
                ["systemctl", "--user", "restart", tgt],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=5,
            )
            msg = f"Restart {tgt}: rc={res.returncode} {(res.stdout or '').strip()}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            msg = f"Restart {tgt} failed: {exc}"
        return {"tasks_view": "action", "text": msg[:400], "items": ""}

    if act == "git_status":
        if not tgt or "/" in tgt or ".." in tgt:
            return {"tasks_view": "action", "text": "Invalid project name", "items": ""}
        p = Path.home() / "projects" / tgt
        if not p.is_dir():
            return {"tasks_view": "action", "text": f"Missing: {p}", "items": ""}
        try:
            res = subprocess.run(
                ["git", "-C", str(p), "status", "-sb"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=3,
            )
            out = (res.stdout or "").strip() or "Clean"
        except (OSError, subprocess.TimeoutExpired) as exc:
            out = f"git error: {exc}"
        return {"tasks_view": "action", "text": f"[{tgt}]\n{out[:900]}", "items": ""}

    if act == "clean_tmp":
        removed = 0
        for p in Path("/tmp").glob("nexa_*"):
            try:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return {"tasks_view": "action", "text": f"Cleaned {removed} temporary nexa_* item(s) in /tmp.", "items": ""}

    return {"tasks_view": "action", "text": f"Unknown action: {act}", "items": ""}


def _resolve_path(path_str):
    if not path_str:
        return Path.home()
    p = Path(os.path.expanduser(path_str))
    try:
        return p.resolve()
    except OSError:
        return p


def files_list(path_str):
    p = _resolve_path(path_str)
    if not p.exists() or not p.is_dir():
        p = Path.home()
    parent = str(p.parent) if str(p) != "/" else "/"
    dirs = []
    files = []
    try:
        for ent in sorted(p.iterdir(), key=lambda x: x.name.lower()):
            if ent.name.startswith("._"):
                continue
            if len(dirs) + len(files) >= 24:
                break
            name = ent.name[:44].replace("|", "_").replace("\n", " ")
            try:
                if ent.is_dir():
                    dirs.append(f"D|{name}|0")
                else:
                    sz = ent.stat().st_size
                    files.append(f"F|{name}|{sz}")
            except OSError:
                continue
    except OSError as exc:
        return {"path": str(p), "parent": parent, "entries": f"F|ERR:{str(exc)[:40]}|0"}
    entries = "\n".join(dirs + files)
    return {"path": str(p)[:155], "parent": parent[:155], "entries": entries[:1100]}


def files_read(path_str):
    p = _resolve_path(path_str)
    if not p.is_file():
        return {"path": str(p)[:155], "file_text": f"[Not a readable file: {p}]"}
    try:
        sz = p.stat().st_size
        with open(p, "rb") as f:
            raw = f.read(1024)
    except OSError as exc:
        return {"path": str(p)[:155], "file_text": f"[Read error: {exc}]"}
    if b"\x00" in raw:
        return {"path": str(p)[:155], "file_text": f"[Binary file: {sz} bytes]"}
    txt = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if sz > 1024:
        txt = txt[:980] + f"\n... [truncated {sz} bytes]"
    return {"path": str(p)[:155], "file_text": txt[:1100]}


_SYS_ANSI_RE = re.compile(r"\x1b\[[0-9;?<>!]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})$")


def _clean_cli(text):
    return _SYS_ANSI_RE.sub("", (text or "").replace("\r", "")).strip()


def _split_nmcli_escaped(line):
    """Split a terse nmcli ':' line respecting '\\:' escaped colons."""
    parts = []
    cur = []
    esc = False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _run_cmd(args, timeout=5.0):
    try:
        res = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return res.returncode, _clean_cli(res.stdout)
    except FileNotFoundError:
        return 127, f"{args[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, f"{args[0]} timed out"
    except OSError as exc:
        return 1, str(exc)


def wifi_scan_snapshot(rescan=True, status_msg=""):
    if not shutil.which("nmcli"):
        return {
            "wifi_radio": False,
            "wifi_busy": False,
            "connected_ssid": "",
            "wifi_ip": "",
            "wifi_status": "nmcli not installed on Radxa",
            "rwifi_items": "",
        }

    rc_rad, out_rad = _run_cmd(["nmcli", "radio", "wifi"], timeout=2.5)
    radio_on = (rc_rad == 0 and out_rad.lower().startswith("enabled"))

    # Active Wi-Fi connection + IP
    conn_ssid = ""
    rc_act, out_act = _run_cmd(["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "con", "show", "--active"], timeout=2.5)
    if rc_act == 0:
        for ln in out_act.splitlines():
            cols = _split_nmcli_escaped(ln)
            if len(cols) >= 3 and "wireless" in cols[1]:
                conn_ssid = cols[0][:44]
                break

    wifi_ip = _read_ip("wlan0") if conn_ssid else ""

    rows = []
    if radio_on:
        args = ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"]
        if rescan:
            rc_ls, out_ls = _run_cmd(args + ["--rescan", "yes"], timeout=8.0)
            if rc_ls != 0:
                rc_ls, out_ls = _run_cmd(args, timeout=3.0)
        else:
            rc_ls, out_ls = _run_cmd(args, timeout=3.0)

        if rc_ls == 0:
            best = {}
            for ln in out_ls.splitlines():
                cols = _split_nmcli_escaped(ln)
                if len(cols) < 4:
                    continue
                in_use = "*" if cols[0].strip() == "*" else ""
                ssid = cols[1].replace("|", "_").replace("\n", " ").strip()[:32]
                if not ssid:
                    continue
                try:
                    sig = int(cols[2].strip())
                except ValueError:
                    sig = 0
                sec = cols[3].replace("|", "/").strip()[:16] or "OPEN"
                if in_use and not conn_ssid:
                    conn_ssid = ssid[:44]
                prev = best.get(ssid)
                if prev is None or (in_use and not prev[0]) or (bool(in_use) == bool(prev[0]) and sig > prev[1]):
                    best[ssid] = (in_use, sig, sec)

            ordered = sorted(best.items(), key=lambda kv: (0 if kv[1][0] else 1, -kv[1][1], kv[0].lower()))
            for ssid, (in_use, sig, sec) in ordered[:14]:
                rows.append(f"{in_use}|{ssid}|{sig}|{sec}")

    if not status_msg:
        if not radio_on:
            status_msg = "Radxa Wi-Fi radio OFF"
        elif conn_ssid:
            status_msg = f"Connected: {conn_ssid[:24]}"
        else:
            status_msg = f"Found {len(rows)} AP(s)"

    return {
        "wifi_radio": radio_on,
        "wifi_busy": False,
        "connected_ssid": conn_ssid[:44],
        "wifi_ip": (wifi_ip or "")[:22],
        "wifi_status": status_msg[:60],
        "rwifi_items": "\n".join(rows)[:720],
    }


def wifi_connect(ssid, password=""):
    ssid = (ssid or "").strip()
    if not ssid:
        return wifi_scan_snapshot(rescan=False, status_msg="Missing SSID")
    if password:
        rc, out = _run_cmd(["nmcli", "dev", "wifi", "connect", ssid, "password", password], timeout=18.0)
    else:
        rc, out = _run_cmd(["nmcli", "con", "up", ssid], timeout=12.0)
        if rc != 0:
            rc, out = _run_cmd(["nmcli", "dev", "wifi", "connect", ssid], timeout=18.0)
    msg = f"Connected: {ssid[:24]}" if rc == 0 else f"Fail: {(out.splitlines()[-1] if out else 'err')[:48]}"
    return wifi_scan_snapshot(rescan=False, status_msg=msg)


def wifi_disconnect():
    rc, out = _run_cmd(["nmcli", "dev", "disconnect", "wlan0"], timeout=6.0)
    msg = "Disconnected wlan0" if rc == 0 else f"Disc: {(out.splitlines()[-1] if out else 'err')[:48]}"
    return wifi_scan_snapshot(rescan=False, status_msg=msg)


def wifi_power(on):
    state = "on" if on else "off"
    rc, out = _run_cmd(["nmcli", "radio", "wifi", state], timeout=4.0)
    msg = f"Wi-Fi radio {state.upper()}" if rc == 0 else f"Radio err: {out[:44]}"
    return wifi_scan_snapshot(rescan=bool(on), status_msg=msg)


def _parse_btctl_devices(output):
    out = {}
    for ln in output.splitlines():
        ln = ln.strip()
        if not ln.startswith("Device "):
            continue
        parts = ln.split(None, 2)
        if len(parts) < 2 or not _MAC_RE.match(parts[1]):
            continue
        mac = parts[1].upper()
        name = (parts[2] if len(parts) > 2 else mac).replace("|", "_").strip()[:32]
        out[mac] = name
    return out


def bt_snapshot(status_msg="", scanning=False):
    if not shutil.which("bluetoothctl"):
        return {
            "bt_powered": False,
            "bt_scanning": False,
            "bt_name": "none",
            "bt_status": "bluetoothctl not installed",
            "rbt_items": "",
        }

    rc_sh, out_sh = _run_cmd(["bluetoothctl", "show"], timeout=2.5)
    bt_name = "radxa-bt"
    powered = False
    if rc_sh == 0:
        for ln in out_sh.splitlines():
            s = ln.strip()
            if s.startswith("Name:"):
                bt_name = s.split(":", 1)[1].strip()[:30] or bt_name
            elif s.startswith("Powered:"):
                powered = (s.split(":", 1)[1].strip().lower() == "yes")

    all_devs = {}
    conn_macs = set()
    paired_macs = set()
    if powered:
        rc_d, out_d = _run_cmd(["bluetoothctl", "devices"], timeout=2.5)
        if rc_d == 0:
            all_devs.update(_parse_btctl_devices(out_d))
        rc_c, out_c = _run_cmd(["bluetoothctl", "devices", "Connected"], timeout=2.5)
        if rc_c == 0:
            c_map = _parse_btctl_devices(out_c)
            conn_macs.update(c_map.keys())
            all_devs.update(c_map)
        rc_p, out_p = _run_cmd(["bluetoothctl", "devices", "Paired"], timeout=2.5)
        if rc_p == 0:
            p_map = _parse_btctl_devices(out_p)
            paired_macs.update(p_map.keys())
            all_devs.update(p_map)

    ranked = []
    for mac, name in all_devs.items():
        if mac in conn_macs:
            st, prio = "C", 0
        elif mac in paired_macs:
            st, prio = "P", 1
        else:
            st, prio = "F", 2
        ranked.append((prio, st, mac, name))
    ranked.sort(key=lambda x: (x[0], x[3].lower(), x[2]))

    rows = [f"{st}|{mac}|{name}" for _, st, mac, name in ranked[:14]]
    if not status_msg:
        if not powered:
            status_msg = "Radxa BT OFF"
        else:
            status_msg = f"BT ON ({len(conn_macs)} conn / {len(rows)} devs)"

    return {
        "bt_powered": powered,
        "bt_scanning": bool(scanning),
        "bt_name": bt_name[:30],
        "bt_status": status_msg[:60],
        "rbt_items": "\n".join(rows)[:720],
    }


def bt_scan(timeout_s=5):
    if not shutil.which("bluetoothctl"):
        return bt_snapshot(status_msg="bluetoothctl missing")
    rc, out = _run_cmd(["bluetoothctl", "--timeout", str(int(timeout_s)), "scan", "on"], timeout=float(timeout_s) + 3.0)
    msg = "BT scan complete" if rc in (0, 124) else f"Scan err: {(out.splitlines()[-1] if out else 'err')[:44]}"
    return bt_snapshot(status_msg=msg, scanning=False)


def bt_action(action, mac=""):
    act = (action or "").strip().lower()
    mac = (mac or "").strip().upper()
    if act == "power_on":
        rc, out = _run_cmd(["bluetoothctl", "power", "on"], timeout=4.0)
        return bt_snapshot("BT Powered ON" if rc == 0 else f"Power err: {out[:40]}")
    if act == "power_off":
        rc, out = _run_cmd(["bluetoothctl", "power", "off"], timeout=4.0)
        return bt_snapshot("BT Powered OFF" if rc == 0 else f"Power err: {out[:40]}")
    if not _MAC_RE.match(mac):
        return bt_snapshot("Invalid BT MAC")
    if act == "connect":
        _run_cmd(["bluetoothctl", "trust", mac], timeout=3.0)
        rc, out = _run_cmd(["bluetoothctl", "connect", mac], timeout=12.0)
        msg = f"Connected {mac[-8:]}" if rc == 0 else f"Conn fail: {(out.splitlines()[-1] if out else 'err')[:40]}"
        return bt_snapshot(msg)
    if act == "disconnect":
        rc, out = _run_cmd(["bluetoothctl", "disconnect", mac], timeout=6.0)
        msg = f"Disconnected {mac[-8:]}" if rc == 0 else f"Disc fail: {out[:40]}"
        return bt_snapshot(msg)
    if act == "pair":
        _run_cmd(["bluetoothctl", "trust", mac], timeout=3.0)
        rc, out = _run_cmd(["bluetoothctl", "pair", mac], timeout=15.0)
        if rc == 0:
            _run_cmd(["bluetoothctl", "connect", mac], timeout=10.0)
        msg = f"Paired {mac[-8:]}" if rc == 0 else f"Pair fail: {(out.splitlines()[-1] if out else 'err')[:40]}"
        return bt_snapshot(msg)
    if act == "remove":
        rc, out = _run_cmd(["bluetoothctl", "remove", mac], timeout=5.0)
        msg = f"Removed {mac[-8:]}" if rc == 0 else f"Rem fail: {out[:40]}"
        return bt_snapshot(msg)
    return bt_snapshot(f"Unknown BT act: {act[:20]}")

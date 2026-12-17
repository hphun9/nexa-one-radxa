"""Unit tests for NEXA ONE Full Mode Radxa daemon."""
import base64
import json
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from radxa_daemon import system_ops
from radxa_daemon.protocol import Session
from radxa_daemon.workers import CodexWorker, PtyScreenBuffer, TerminalWorker, strip_ansi


def _hello_pkt():
    return json.dumps(
        {
            "version": 1,
            "id": "1",
            "type": "request",
            "method": "hello",
            "params": {"device": "nexa-ui", "versions": [1]},
        }
    ).encode() + b"\n"


class TestRadxaDaemon(unittest.TestCase):
    def test_ansi_strip_and_screen_buf(self):
        raw = "\x1b[32mOK\x1b[0m\r\nnext\x1b]0;title\x07line"
        self.assertEqual(strip_ansi(raw), "OK\nnextline")
        sb = PtyScreenBuffer()
        sb.feed("ab\bc\r\n12345\rXY")
        self.assertEqual(sb.render(), "ac\nXY345")
        # Long OSC7 sequence split across chunks + clear-screen sequence
        sb.feed("\x1b]7;/home/radxa/very/long/")
        sb.feed("nested/project/path\x07ok")
        self.assertNotIn("nested/project", sb.render())
        self.assertIn("ok", sb.render())
        sb.feed("\x1b[2Jfresh$")
        self.assertEqual(sb.render(), "fresh$")

    def test_hello_and_status(self):
        s = Session(
            sample=lambda: {"cpu": 12.5, "ram": 41.0, "temp": 55.2, "disk": 46.3, "network": "wlan0", "ip": "192.168.1.215", "uptime_s": 3600},
            transcriber=mock.Mock(),
        )
        replies = list(s.feed(_hello_pkt()))
        msg = json.loads(replies[0])
        self.assertEqual(msg["result"]["selected"], 1)
        self.assertIn("ai.ask", msg["result"]["methods"])
        self.assertFalse(any(name.startswith("term.") for name in msg["result"]["methods"]))
        self.assertIn("net.wifi.scan", msg["result"]["methods"])
        self.assertIn("net.bt.scan", msg["result"]["methods"])
        self.assertIn("files.read", msg["result"]["methods"])
        self.assertEqual(s.pop_events(), [])
        for name in ("term.exec", "term.input", "term.sync", "term.clear", "term.interrupt"):
            pkt = {"version": 1, "id": "3", "type": "request", "method": name, "params": {}}
            self.assertEqual(s.handle(json.dumps(pkt).encode())["error"], "unknown_method")

        req = json.dumps({"version": 1, "id": "2", "type": "request", "method": "system.status", "params": {}}).encode() + b"\n"
        st = json.loads(list(s.feed(req))[0])
        self.assertEqual(st["result"]["ip"], "192.168.1.215")
        self.assertEqual(st["result"]["uptime_s"], 3600)
        self.assertFalse(st["result"]["ai_busy"])

    def test_sysfs_link_without_sockets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, state in (("lo", "up"), ("eth0", "down"), ("wlan0", "up")):
                (root / name).mkdir()
                (root / name / "operstate").write_text(state)
            self.assertEqual(system_ops._sysfs_link(root), "wlan0")
            (root / "wlan0" / "operstate").write_text("down")
            self.assertEqual(system_ops._sysfs_link(root), "down")
            self.assertEqual(system_ops._sysfs_link(root / "missing"), "unknown")

    def test_monitor_reconnect_and_frame_limits(self):
        sample = {"cpu": 4.0, "ram": 21.0, "temp": None, "disk": 25.0, "network": "down"}

        def request(method, params=None):
            return json.dumps({"type": "request", "id": "007", "version": 1,
                               "method": method, "params": params or {}}).encode() + b"\n"

        session = Session(sample=sample.copy)
        self.assertEqual(list(session.feed(_hello_pkt()[:10])), [])
        packets = list(session.feed(_hello_pkt()[10:] + request("system.status")))
        self.assertEqual(json.loads(packets[0])["result"]["selected"], 1)
        self.assertEqual(json.loads(packets[1])["id"], "007")
        self.assertIsNone(json.loads(packets[1])["result"]["temp"])
        list(session.feed(request("subscribe", {"event": "system.status"})))
        self.assertEqual(json.loads(session.event())["data"]["disk"], 25)
        list(session.feed(_hello_pkt()))
        self.assertIsNone(session.event())
        replies = list(session.feed(b"x" * 4097 + b"\n" + request("ping")))
        self.assertEqual(json.loads(replies[0])["error"], "too_large")
        self.assertTrue(json.loads(replies[1])["result"]["pong"])
        approval = list(session.feed(request("system.power.request", {"action": "shutdown"})))
        self.assertEqual(json.loads(approval[0])["result"]["approval"], "local_tty_required")

    def test_terminal_cd_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "sub"
            sub.mkdir()
            tw = TerminalWorker(initial_cwd=tmp, timeout_s=5)
            try:
                done = threading.Event()
                res = {}

                def cb(payload):
                    res.update(payload)
                    if "SUB_OK" in payload.get("term_out", "") and str(sub.name) in payload.get("cwd", ""):
                        done.set()

                tw.attach_callback(cb)
                self.assertTrue(tw.run("cd sub && echo SUB_OK"))
                self.assertTrue(done.wait(5))
                self.assertEqual(Path(res["cwd"]).resolve(), sub.resolve())

                # Raw input + clear work cleanly on the interactive PTY
                done2 = threading.Event()
                tw.attach_callback(lambda p: done2.set() if "RAW_HI" in p.get("term_out", "") else None)
                self.assertTrue(tw.send_input("echo RAW_HI\n"))
                self.assertTrue(done2.wait(5))

                cleared = tw.clear()
                self.assertEqual(cleared["cwd"], str(Path(res["cwd"]).resolve()))
            finally:
                tw.close()

    def test_codex_worker_read_only_and_devnull(self):
        cw = CodexWorker(codex_bin="/fake/codex", timeout_s=5)
        captured = {}

        class FakeProc:
            def __init__(self, cmd):
                self.pid = 99999
                out_idx = cmd.index("-o") + 1
                Path(cmd[out_idx]).write_text("Radxa healthy.", encoding="utf-8")
                self._lines = ["session id: 12345678-1234-1234-1234-1234567890ab\n"]
                self.stdout = self

            def readline(self):
                return self._lines.pop(0) if self._lines else ""

            def read(self):
                return ""

            def poll(self):
                return 0 if not self._lines else None

            def wait(self, timeout=None):
                return 0

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["stdin"] = kwargs.get("stdin")
            return FakeProc(cmd)

        done = threading.Event()
        res = {}
        with mock.patch("radxa_daemon.workers.subprocess.Popen", side_effect=fake_popen), \
             mock.patch("radxa_daemon.workers.select.select", side_effect=lambda r, w, x, t: (r, [], [])):
            self.assertTrue(cw.ask("check status", False, lambda p: (res.update(p), done.set()), mode="rw"))
            self.assertTrue(done.wait(5))

        self.assertEqual(captured["stdin"], subprocess.DEVNULL)
        self.assertIn("-s", captured["cmd"])
        self.assertIn("workspace-write", captured["cmd"])
        self.assertTrue(res["ok"])
        self.assertIn("You: check status", res["ai_text"])
        self.assertIn("Codex: Radxa healthy.", res["ai_text"])
        self.assertEqual(cw.last_session_id, "12345678-1234-1234-1234-1234567890ab")

    def test_voice_protocol_and_cancel(self):
        fake_stt = mock.Mock()
        fake_stt.transcribe_pcm16.return_value = ("Kiem tra nhiet do", "")
        cw = CodexWorker(codex_bin="/fake/codex", timeout_s=5)
        s = Session(
            sample=lambda: {"cpu": 5.0, "ram": 20.0, "temp": 45.0, "disk": 30.0, "network": "wlan0", "ip": "192.168.1.215", "uptime_s": 10},
            codex=cw,
            transcriber=fake_stt,
        )
        list(s.feed(_hello_pkt()))
        s.pop_events()

        pcm = struct.pack("<1920h", *([500] * 1920))  # 3840 bytes (5 x 768B chunks)
        reqs = [
            {"version": 1, "id": "30", "type": "request", "method": "ai.voice.begin", "params": {"rate": 16000, "bytes": len(pcm), "lang": "vi", "mode": "ro"}},
        ]
        seq_idx = 0
        for off in range(0, len(pcm), 768):
            b64 = base64.b64encode(pcm[off : off + 768]).decode("ascii")
            reqs.append({"version": 1, "id": str(31 + seq_idx), "type": "request", "method": "ai.voice.chunk", "params": {"seq": seq_idx, "data": b64}})
            seq_idx += 1
        reqs.append({"version": 1, "id": "40", "type": "request", "method": "ai.voice.end", "params": {"chunks": seq_idx}})

        class FakeProc2:
            def __init__(self, cmd):
                self.pid = 88888
                out_idx = cmd.index("-o") + 1
                Path(cmd[out_idx]).write_text("CPU temp 45C.", encoding="utf-8")
                self._lines = ["session id: aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n"]
                self.stdout = self

            def readline(self):
                return self._lines.pop(0) if self._lines else ""

            def read(self):
                return ""

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        with mock.patch("radxa_daemon.workers.subprocess.Popen", side_effect=lambda cmd, **kw: FakeProc2(cmd)), \
             mock.patch("radxa_daemon.workers.select.select", side_effect=lambda r, w, x, t: (r, [], [])):
            for r in reqs:
                rep = json.loads(list(s.feed(json.dumps(r).encode() + b"\n"))[0])
                self.assertNotIn("error", rep)
            got = []
            for _ in range(50):
                got.extend(s.pop_events())
                if any(b'"event":"ai.reply"' in e for e in got):
                    break
                threading.Event().wait(0.02)

        joined = b"".join(got)
        self.assertIn(b'"event":"ai.progress"', joined)
        self.assertIn(b"Kiem tra nhiet do", joined)
        self.assertIn(b"CPU temp 45C.", joined)

        # Cancel while idle returns False cleanly; power request returns local_tty_required without PowerApproval
        creq = json.dumps({"version": 1, "id": "33", "type": "request", "method": "ai.cancel", "params": {}}).encode() + b"\n"
        self.assertFalse(json.loads(list(s.feed(creq))[0])["result"]["ai_cancelled"])
        preq = json.dumps({"version": 1, "id": "34", "type": "request", "method": "system.power.request", "params": {"action": "restart"}}).encode() + b"\n"
        self.assertEqual(json.loads(list(s.feed(preq))[0])["result"]["approval"], "local_tty_required")

    def test_files_list_and_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "docs").mkdir()
            (p / "hello.txt").write_text("line1\nline2\n", encoding="utf-8")
            (p / "bin.dat").write_bytes(b"\x00\x01\x02\x03")

            ls = system_ops.files_list(tmp)
            self.assertIn("D|docs|0", ls["entries"])
            self.assertIn("F|hello.txt|", ls["entries"])

            rd_txt = system_ops.files_read(str(p / "hello.txt"))
            self.assertEqual(rd_txt["file_text"], "line1\nline2\n")

            rd_bin = system_ops.files_read(str(p / "bin.dat"))
            self.assertIn("Binary file", rd_bin["file_text"])

    def test_tasks_info_overview(self):
        ov = system_ops.tasks_info("overview")
        self.assertEqual(ov["tasks_view"], "overview")
        self.assertIn("Codex:", ov["text"])

    def test_radxa_wifi_and_bt_protocol(self):
        s = Session(sample=lambda: {"cpu": 5.0, "ram": 20.0, "temp": 45.0, "disk": 30.0, "network": "wlan0", "ip": "192.168.1.215", "uptime_s": 10}, transcriber=mock.Mock())
        list(s.feed(_hello_pkt()))
        s.pop_events()

        fake_wifi = {
            "wifi_radio": True,
            "wifi_busy": False,
            "connected_ssid": "KhanhMap",
            "wifi_ip": "192.168.1.215",
            "wifi_status": "Connected: KhanhMap",
            "rwifi_items": "*|KhanhMap|80|WPA2\n|Hotspot|65|WPA2",
        }
        fake_bt = {
            "bt_powered": True,
            "bt_scanning": False,
            "bt_name": "radxa-zero3",
            "bt_status": "BT ON (1 conn / 1 devs)",
            "rbt_items": "C|AA:BB:CC:11:22:33|JBL Speaker",
        }
        with mock.patch("radxa_daemon.system_ops.wifi_scan_snapshot", return_value=fake_wifi), \
             mock.patch("radxa_daemon.system_ops.bt_scan", return_value=fake_bt):
            wreq = json.dumps({"version": 1, "id": "10", "type": "request", "method": "net.wifi.scan", "params": {}}).encode() + b"\n"
            wrep = json.loads(list(s.feed(wreq))[0])
            self.assertTrue(wrep["result"]["wifi_accepted"])

            breq = json.dumps({"version": 1, "id": "11", "type": "request", "method": "net.bt.scan", "params": {}}).encode() + b"\n"
            brep = json.loads(list(s.feed(breq))[0])
            self.assertTrue(brep["result"]["bt_accepted"])

            # Wait briefly for daemon worker threads to emit both net.wifi and net.bt events
            got = []
            for _ in range(80):
                got.extend(s.pop_events())
                if any(b'"event":"net.wifi"' in e for e in got) and any(b'"event":"net.bt"' in e for e in got):
                    break
                threading.Event().wait(0.02)
            joined = b"".join(got)
            self.assertIn(b'"event":"net.wifi"', joined)
            self.assertIn(b'"event":"net.bt"', joined)
            self.assertIn(b"KhanhMap", joined)
            self.assertIn(b"JBL Speaker", joined)


if __name__ == "__main__":
    unittest.main()

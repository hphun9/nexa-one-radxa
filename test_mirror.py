import base64
import os
import pty
import threading
import unittest
import zlib

import serial
from PIL import Image

import nexa_mirror as m


class MirrorTest(unittest.TestCase):
    def test_alpha_consent_and_framing(self):
        import alpha_link as a

        class Fake:
            def __init__(self, status):
                self.status = status
                self.sent = []

            def write(self, data):
                self.sent.append(data)
                return len(data)

            def read_until(self, size):
                reply = self.status if len(self.sent) == 1 else b"STAGED"
                return b"NEXA_RESP:ALPHA " + reply + b"\n"

        token = b"sk-" + b"x" * 180
        for data in [
            b"short",
            token + b"\n",
            token + b"|",
            token + b"\x00",
            b"sk-" + b"x" * 317,
        ]:
            p = Fake(b"READY")
            self.assertEqual(a.dispatch(p, data), b"INVALID")
            self.assertEqual(p.sent, [])
        for status in [b"CLOSED", b"SAVED"]:
            p = Fake(status)
            self.assertEqual(a.dispatch(p, token), b"CLOSED")
            self.assertEqual(p.sent, [b"\nNEXA_CMD:ALPHA_STATUS\n"])
        p = Fake(b"READY")
        self.assertEqual(a.dispatch(p, token), b"STAGED")
        self.assertEqual(p.sent[-1], b"\nNEXA_CMD:ALPHA_IMPORT " + token + b"\n")
        self.assertEqual(len(p.sent), 2)
        self.assertEqual(a.dispatch(Fake(b"SAVED"), b"STATUS"), b"SAVED")

    @unittest.skipUnless(os.name == "posix", "POSIX helper")
    def test_hidden_sender(self):
        from unittest.mock import patch

        import alpha_mac as mac

        secret = b"sk-" + b"x" * 160
        self.assertIn("with hidden answer", mac.SCRIPT)
        with patch.object(mac.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b"STAGED\n"
            self.assertEqual(mac.send(["ssh"], secret), b"STAGED")
            self.assertNotIn(secret.decode(), str(run.call_args.args))
            self.assertEqual(run.call_args.kwargs["input"], secret)
            run.return_value.stdout = secret
            with self.assertRaises(SystemExit) as ctx:
                mac.send(["ssh"])
            self.assertNotIn(secret.decode(), str(ctx.exception))
        with (
            patch.object(mac, "send", return_value=b"CLOSED"),
            patch.object(mac, "prompt") as prompt,
        ):
            with self.assertRaises(SystemExit):
                mac.setup(["ssh"])
            prompt.assert_not_called()

    def test_pack(self):
        im = Image.new("RGB", (480, 320))
        for x, value in enumerate(["red", "lime", "blue", "white"]):
            im.paste(value, (x, 0, x + 1, 1))
        pixels = m.rgb565(im)
        self.assertEqual(len(pixels), 307200)
        self.assertEqual(pixels[:8].hex(), "00f8e0071f00ffff")
        self.assertEqual(
            m.fit(Image.new("RGB", (800, 400), "white")).getpixel((0, 0)), (0, 0, 0)
        )

    def test_lines(self):
        data = bytes(range(256)) * 1200
        lines = list(m.packet(12, 45, data))
        self.assertLessEqual(max(map(len, lines)), 3000)
        first = lines[0].decode().split()
        self.assertEqual(first[:3], ["MXB", "12", "45"])
        self.assertEqual(lines[-1], b"MXE 45\n")
        packed = b"".join(
            base64.b64decode(l[4:].strip(), validate=True) for l in lines[1:-1]
        )
        self.assertEqual(int(first[3]), len(packed))
        self.assertEqual(zlib.decompress(packed), data)
        with self.assertRaises(ValueError):
            list(m.packet(1, 1, b"short"))

    def test_slow_panel_keeps_tty_and_discards_late_touch(self):
        from unittest.mock import Mock, patch

        for frame_timeout in (False, True):
            with self.subTest(frame_timeout=frame_timeout):
                port = Mock()
                port.write.side_effect = len
                pointer = Mock()
                capture = Mock(return_value=Image.new("RGB", (480, 480), "blue"))
                port.read_until.side_effect = [
                    *([b"NEXA_RESP:VIEW 1 3 0\n"] if frame_timeout else []),
                    TimeoutError("delayed reply"),
                    b"NEXA_RESP:TOUCH 3 C 1 2 1 2\n",
                    b"NEXA_RESP:VIEW 1 3 1\n",
                    b"NEXA_RESP:SLEEP ready=1 slices=0 ms=0 ",
                    b"gpio=0 timer=0 err=0 fault=0\n",
                    b"NEXA_RESP:VIEW 1 4 0\n",
                    b"NEXA_RESP:VIEW 1 4 1\n",
                ]
                with patch("time.sleep"):
                    self.assertEqual(
                        m.stream(port, capture, 6, limit=1, pointer=pointer), 1
                    )
                port.close.assert_not_called()
                pointer.assert_not_called()
                pointer.heartbeat.assert_any_call(False)
                self.assertEqual(capture.call_count, 1 + int(frame_timeout))
                commands = [
                    c.args[0].strip()
                    for c in port.write.call_args_list
                    if b"NEXA_CMD:" in c.args[0]
                ]
                self.assertEqual(
                    commands, [b"NEXA_CMD:VIEW", b"NEXA_CMD:SLEEP", b"NEXA_CMD:VIEW"]
                )

    def test_removed_tty_propagates(self):
        from unittest.mock import Mock

        port = Mock()
        port.write.side_effect = len
        port.read_until.side_effect = serial.SerialException("unplugged")
        with self.assertRaises(serial.SerialException):
            m.stream(port, self.fail, 6, limit=1)

    def test_real_pty(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        device = serial.Serial(os.ttyname(slave), timeout=0.2, write_timeout=1)
        self.addCleanup(device.close)
        captures = []
        frames = []

        def capture():
            captures.append(1)
            return Image.new("RGB", m.SIZE, "blue")

        def receiver():
            with os.fdopen(os.dup(master), "rb", buffering=0) as reader:
                ready = False
                chunks = []
                for line in reader:
                    if line.startswith(b"NEXA_CMD:VIEW"):
                        if not ready:
                            frames.append(len(captures))
                            os.write(master, b"NEXA_RESP:VIEW 1 0 0\n")
                            ready = True
                        else:
                            os.write(master, b"NEXA_RESP:VIEW 1 12 0\n")
                    elif line.startswith(b"MXD "):
                        chunks.append(base64.b64decode(line[4:]))
                    elif line.startswith(b"MXE "):
                        frames.append(zlib.decompress(b"".join(chunks)))
                        os.write(master, b"NEXA_RESP:VIEW 1 12 1\n")
                        break

        thread = threading.Thread(target=receiver, daemon=True)
        thread.start()
        self.assertEqual(m.stream(device, capture, 6, limit=1), 1)
        thread.join(1)
        self.assertEqual(frames, [0, b"\x1f\x00" * (480 * 320)])

    def test_wifi(self):
        from pocket_wifi import command, display_name

        ident = "02:00:00:00:00:01"
        for bad in ("", "$(id)", "--help", ident + "\n", "1" * 17):
            with self.assertRaises(ValueError):
                command(bad)
        cmd = command(ident)
        self.assertEqual(cmd[-5:], ["wifi", "connect", ident, "ifname", "wlan0"])
        self.assertIn("--ask", cmd)
        self.assertEqual(
            cmd[cmd.index("/usr/bin/sudo") - 5 : cmd.index("/usr/bin/sudo")],
            [
                "/usr/bin/env",
                "-i",
                "PATH=/usr/bin:/bin",
                "TERM=xterm-256color",
                "LANG=C.UTF-8",
            ],
        )
        self.assertIn("-k", cmd)
        self.assertNotIn("--show-secrets", cmd)
        self.assertNotIn("password", cmd)
        self.assertEqual(command(None)[-3:], ["rescan", "ifname", "wlan0"])
        self.assertEqual(display_name(b"Cafe\nA\x00"), "Cafe?A?")

    def test_portrait(self):
        epoch = (1 << 30) | 3
        for kind in "CRDS":
            msg = f"NEXA_RESP:TOUCH {epoch} {kind} 0 0 319 479".encode()
            self.assertEqual(m.parse_touch(msg, epoch), (kind, 0, 0, 319, 479))
            for bad in (b"320 479", b"319 480"):
                self.assertIsNone(m.parse_touch(msg.replace(b"319 479", bad), epoch))
        self.assertEqual(m.viewport(epoch), (320, 480))
        self.assertEqual(m.viewport(7), (480, 320))
        square = Image.new("RGB", (480, 480), "red")
        square.putpixel((319, 479), (0, 255, 0))
        self.assertEqual(
            m.panel_image(square, epoch, True).getpixel((319, 479)), (0, 255, 0)
        )
        self.assertEqual(m.panel_image(square, epoch, False).size, (320, 480))

    def test_input(self):
        for kind in "CRDS":
            self.assertEqual(
                m.parse_touch(f"NEXA_RESP:TOUCH 9 {kind} 1 2 479 319\n".encode(), 9),
                (kind, 1, 2, 479, 319),
            )
        for bad in [
            b"8 C 1 2 1 2",
            b"9 C 1 2 480 3",
            b"9 S 2 320 1 1",
            b"9 K 0 0 0 0",
            b"9 C 0 0 0 0 text",
            b"9 D -1 3 4 5",
        ]:
            self.assertIsNone(m.parse_touch(b"NEXA_RESP:TOUCH " + bad, 9))
        self.assertIsNone(m.parse_touch(b"NEXA_RESP:TOUCH 0 C 1 1 1 1", 0))

    def test_private_session_only(self):
        from pathlib import Path

        session = Path(__file__).with_name("view-session.sh").read_text()
        self.assertIn("nexa_mirror.py --pocket", session)
        self.assertIn("pocket.py", session)
        self.assertNotIn("--pocket", session.split('if [ "${1:-}" != inner')[0])

    def test_status(self):
        self.assertEqual(m.parse(b"NEXA_RESP:VIEW 1 15 8\n"), (15, 8))
        for bad in [
            b"hello",
            b"NEXA_RESP:VIEW 2 15 8",
            b"NEXA_RESP:VIEW 1 1 -1",
            b"xxxNEXA_RESP:VIEW 1 1 1",
            b"NEXA_RESP:VIEW 1 1 2 more",
        ]:
            self.assertIsNone(m.parse(bad))


if __name__ == "__main__":
    unittest.main()

"""Run in an isolated 480x320 Xvfb, never on a shared desktop."""

import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import ImageGrab

from nexa_mirror import Pointer, receive
from pocket import APPS, Gtk, Pocket


def spin(delay=0.15):
    end = time.monotonic() + delay
    while time.monotonic() < end:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.01)


def check(app, name):
    spin(0.5)
    assert app.stack.get_visible_child_name() == name
    assert tuple(app.win.get_size()) == (480, 320), (name, tuple(app.win.get_size()))
    if os.getenv("POCKET_IMAGES"):
        ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(name + ".png")


if __name__ == "__main__":
    assert os.environ.get("POCKET_TEST") == "1"
    with TemporaryDirectory() as root:
        app = Pocket(Path(root))
        check(app, "Home")
        from unittest.mock import patch

        import pocket_wifi

        with patch.object(
            pocket_wifi,
            "networks",
            return_value=[
                (True, 86, "Current", "02:00:00:00:00:01", True),
                (False, 64, "Cafe", "02:00:00:00:00:02", True),
            ],
        ):
            app.go("Settings")
            spin()
            app.wifi_button.clicked()
            spin(0.4)
            assert app.page == "Wifi" and len(app.aps.get_children()) == 2
            assert not app.aps.get_children()[0].get_sensitive()
            with patch.object(
                pocket_wifi, "command", return_value=["/usr/bin/sleep", "2"]
            ) as cmd:
                app.aps.get_children()[1].clicked()
                spin()
                cmd.assert_not_called()
                app.confirm.clicked()
                spin(0.25)
                auth = app.auth
                assert auth is not None and app.keys.get_visible()
                app.go("Home")
                app.toggle()
                spin(0.2)
                assert app.page == "Wifi" and not app.keys.get_visible()
                app.toggle()
                spin(0.2)
                assert app.keys.get_visible() and app.auth is auth and app.term is None
                spin(2)
                cmd.assert_called_once_with("02:00:00:00:00:02")
                assert app.auth is None and not app.keys.get_visible()
            app.go("Home")
            spin(0.4)
        for _, icon, _ in APPS:
            assert Gtk.IconTheme.get_default().has_icon(icon + "-symbolic"), icon
        for _ in range(30):
            if app.win.is_active():
                break
            spin(0.1)
        assert app.win.is_active()
        pointer = Pointer()
        from unittest.mock import Mock

        from Xlib.xobject.drawable import Window

        assert isinstance(pointer.root, Window)
        for stamp in (100, 2**32 - 1, 2**32, 2**32 + 10):
            with patch("time.monotonic", return_value=stamp):
                pointer.heartbeat(True)
                pointer.x.sync()
                assert app.panel_active()
            with patch("time.monotonic", return_value=stamp + 8):
                assert not app.panel_active()
            pointer.heartbeat(False)
            pointer.x.sync()
            assert not app.panel_active()
        import pocket_media

        with (
            patch.object(
                pocket_media,
                "inventory",
                return_value=[("02:00:00:00:00:01", "Demo", False, False)],
            ),
            patch.object(
                pocket_media, "connect_audio", return_value="fixture"
            ) as route,
        ):
            app.go("Settings")
            app.bt_button.clicked()
            check(app, "Bluetooth")
            app.bt_scan.clicked()
            spin(0.5)
            app.bt_devices.get_children()[0].clicked()
            assert not route.called
            app.bt_devices.get_children()[0].clicked()
            spin(0.5)
            route.assert_called_once_with("02:00:00:00:00:01")
            assert "A2DP" in app.bt_status.get_text()
        with patch.object(pocket_media, "Receiver") as factory:
            fake = Mock(code="", frame=bytes([255, 0, 0]) * 480**2)
            fake.expired.return_value = False
            factory.return_value = fake
            app.go("Settings")
            app.phone_button.clicked()
            check(app, "Phone")
            assert not factory.called
            app.phone_keys()
            spin(0.45)
            assert app.keys.get_visible() and tuple(app.win.get_size()) == (480, 320)
            app.phone_url.set_text("rtsp://192.168.3.9:8554/live")
            pointer.heartbeat(True)
            spin()
            app.android_button.clicked()
            spin(0.55)
            assert app.picture.get_pixbuf() is not None
            assert tuple(app.win.get_size()) == (480, 320)
            pointer.heartbeat(False)
            spin(0.5)
            fake.stop.assert_called_once()
            assert app.picture.get_pixbuf() is None
            pointer.heartbeat(True)
            spin()
            app.apple_button.clicked()
            spin(0.3)
            app.go("Home")
            assert fake.stop.call_count == 2 and app.picture.get_pixbuf() is None
        print(
            "PASS Pocket Bluetooth selection, view-only display and leave/USB teardown"
        )
        app.go("Home")
        spin(0.5)

        class Wire:
            def __init__(self, epoch):
                self.lines = [
                    b"NEXA_RESP:TOUCH 15 C 61 93 61 93\n",
                    f"NEXA_RESP:VIEW 1 {epoch} 3\n".encode(),
                ]

            def read_until(self, size):
                return self.lines.pop(0)

        receive(Wire(16), time.monotonic() + 1, pointer, 15)
        spin()
        assert app.page == "Home"
        receive(Wire(15), time.monotonic() + 1, pointer, 15)
        check(app, "Terminal")
        assert app.keys.get_allocated_height() <= 108, app.keys.get_allocated_height()
        pointer("C", 24, 180, 24, 180)
        spin()
        pointer("C", 458, 236, 458, 236)
        spin()
        pointer("C", 180, 298, 180, 298)
        check(app, "Home")
        pointer("C", 60, 210, 60, 210)
        check(app, "Notes")
        pointer("C", 24, 180, 24, 180)
        spin()
        assert app.note.get_buffer().get_char_count() == 1
        term = app.term
        pointer.root.change_property(pointer.request, 6, 32, [320])
        pointer.x.flush()
        spin(0.6)
        assert tuple(app.win.get_size()) == (320, 480), tuple(app.win.get_size())
        assert app.note.get_buffer().get_char_count() == 1 and app.term is term
        for page in [
            "Terminal",
            "Home",
            "Music",
            "Monitor",
            "Clock",
            "Files",
            "Settings",
            "Phone",
            "Bluetooth",
            "Notes",
        ]:
            app.go(page)
            spin(0.3)
            assert tuple(app.win.get_size()) == (320, 480), (
                page,
                tuple(app.win.get_size()),
            )
            if page == "Notes":
                for mode in ["Shift", "123", "More", "ABC"]:
                    app.key(mode)
                    spin(0.12)
                    assert app.win.get_size()[0] == 320, (
                        mode,
                        tuple(app.win.get_size()),
                    )
        pointer.root.change_property(pointer.request, 6, 32, [480])
        pointer.x.flush()
        spin(0.5)
        assert app.term is term and app.note.get_buffer().get_char_count() == 1
        app.note.get_buffer().set_text("")
        app.go("Home")
        app.go("Terminal")
        check(app, "Terminal")
        assert app.keys.get_visible()
        assert app.keys.get_allocated_height() == 106
        for key in "printf POCKET%s PASS > marker":
            app.key(key)
        app.key("Enter")
        spin(0.65)
        assert (Path(root) / "marker").read_text() == "POCKETPASS"
        # Exercise the foreground PTY, never type or retain a password.
        for key in "grep NoNewPrivs /proc/$$/status > policy; tty > device; LC_ALL=C sudo -kn true 2>authcheck; xset q >/dev/null && touch xok; touch done":
            app.key(key)
        app.key("Enter")
        for _ in range(40):
            if (Path(root) / "done").exists():
                break
            spin(0.1)
        assert (Path(root) / "policy").read_text().split()[-1] == "0"
        assert (Path(root) / "device").read_text().startswith("/dev/pts/")
        assert "a password is required" in (Path(root) / "authcheck").read_text()
        assert "NoNewPrivs:\t1" in Path("/proc/self/status").read_text()
        assert (Path(root) / "xok").is_file(), "Terminal has lost the private desktop"
        assert (
            app.time.translate_coordinates(app.win, app.time.get_allocated_width(), 0)[
                0
            ]
            <= 308
        )
        app.go("Notes")
        check(app, "Notes")
        app.key("a")
        spin()
        app.save()
        assert any(p.read_text() == "a" for p in Path(root).glob("*.txt"))
        app.go("Files")
        check(app, "Files")
        app.go("Monitor")
        check(app, "Monitor")
        app.go("Settings")
        check(app, "Settings")
        app.go("Music")
        check(app, "Music")
        app.go("Clock")
        check(app, "Clock")
        draft = app.note.get_buffer()
        draft.set_text("unsaved")
        draft.set_modified(True)
        app.go("Files")
        app.open_file(Path(root) / "marker")
        assert app.page == "Files"
        assert draft.get_text(*draft.get_bounds(), True) == "unsaved"
        draft.set_modified(False)
        app.open_file(Path(root) / "marker")
        assert app.page == "Notes"
        app.go("Browser")
        check(app, "Browser")
        assert app.web.get_uri() in ("about:blank", None)
        pointer.root.change_property(pointer.request, 6, 32, [320])
        pointer.x.flush()
        spin(0.55)
        assert tuple(app.win.get_size()) == (320, 480), tuple(app.win.get_size())
        pointer.root.change_property(pointer.request, 6, 32, [480])
        pointer.x.flush()
        spin(0.55)
        app.web.load_html("<title>Pocket local page</title><p>Linux</p>", None)
        for _ in range(100):
            if app.web.get_title() == "Pocket local page":
                break
            spin(0.1)
        assert app.web.get_title() == "Pocket local page", app.web.get_title()
        app.go("Home")
        check(app, "Home")
        assert not app.keys.get_visible()
        print(
            "PASS Pocket: VTE user PTY, X11, sudo password policy, restricted UI, 480x320 Home, keyboard, notes save, files, system, audio page, settings, WebKit, Home"
        )

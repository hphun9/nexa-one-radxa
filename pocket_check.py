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
        for _, icon, _ in APPS:
            assert Gtk.IconTheme.get_default().has_icon(icon + "-symbolic"), icon
        assert app.win.is_active()
        pointer = Pointer()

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
        pointer("C", 24, 159, 24, 159)
        spin()
        pointer("C", 458, 227, 458, 227)
        spin()
        pointer("C", 180, 298, 180, 298)
        check(app, "Home")
        pointer("C", 60, 210, 60, 210)
        check(app, "Notes")
        pointer("C", 24, 159, 24, 159)
        spin()
        assert app.note.get_buffer().get_char_count() == 1
        app.note.get_buffer().set_text("")
        app.go("Home")
        app.go("Terminal")
        check(app, "Terminal")
        assert app.keys.get_visible()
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
            <= 360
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
        app.web.load_html("<title>Pocket local page</title><p>Linux</p>", None)
        spin(2)
        assert app.web.get_title() == "Pocket local page", app.web.get_title()
        app.go("Home")
        check(app, "Home")
        assert not app.keys.get_visible()
        print(
            "PASS Pocket: VTE user PTY, X11, sudo password policy, restricted UI, 480x320 Home, keyboard, notes save, files, system, audio page, settings, WebKit, Home"
        )

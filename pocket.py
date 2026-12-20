"""Pocket: a touch-first local desktop for NEXA, running in its own X server."""

import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import gi
from PIL import Image
from Xlib import XK, X, Xatom, display
from Xlib.ext import xtest

import pocket_media
import pocket_wifi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Vte", "2.91")
gi.require_version("WebKit2", "4.1")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gst, Gtk, Pango, Vte, WebKit2

CSS = b"""
* {font-family: 'DejaVu Sans';font-size:14px;color:#eef5f7;}
window, .back, textview text {background:#0a151e;}
button,entry {min-height:0;min-width:0;padding:0 4px;margin:0;border:0;box-shadow:none;text-shadow:none;background:#192e3c;border-radius:8px;}
button:active,button:checked {background:#286065;}
button.tile {background:#122737;border:1px solid #213848;}
button.tile:active {background:#24505d;}
button.nav {background:#10222e;border-radius:0;}
button.nav:active {background:#274859;}
button.key {background:#243a49;border-radius:5px;padding:0;}
button.key label, button.keyactive label {font-size:12px;}
button.keyactive {background:#165354;padding:0;}
button.key:active {background:#397f80;}
button.action {background:#165354;}
button.action label, .brand {color:#87efdb;font-weight:bold;}
.head {background:#0a151e;padding:0 12px;}
.muted {color:#aac2cf;font-size:12px;}
.mono {font-family:'DejaVu Sans Mono';font-size:14px;}
.chip {color:#ffce8d;}
.aqua {color:#79e8d8;}
.ice {color:#a1cfff;}
.rose {color:#ffaca1;}
textview text {padding:6px;}
scrollbar slider {min-width:4px;min-height:6px;}
"""
APPS = [
    ("Terminal", "utilities-terminal", "aqua"),
    ("Browser", "web-browser", "ice"),
    ("Files", "folder", "chip"),
    ("Monitor", "power-profile-performance", "aqua"),
    ("Notes", "accessories-text-editor", "chip"),
    ("Music", "audio-x-generic", "rose"),
    ("Clock", "preferences-system-time", "ice"),
    ("Settings", "emblem-system", "aqua"),
]


def box(vertical=False, space=0):
    return Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL
        if vertical
        else Gtk.Orientation.HORIZONTAL,
        spacing=space,
    )


def style(obj, name):
    obj.get_style_context().add_class(name)
    return obj


def label(text, name=""):
    obj = Gtk.Label(label=text)
    if name:
        style(obj, name)
    return obj


def add(parent, child, grow=False):
    parent.pack_start(child, grow, grow, 0)
    return child


def button(title, fn, name="", height=40):
    b = Gtk.Button()
    b.set_can_focus(False)
    b.set_size_request(-1, height)
    b.add(title if isinstance(title, Gtk.Widget) else label(title))
    if name:
        style(b, name)
    b.connect("clicked", lambda *_: fn())
    return b


def scrolling(widget):
    s = Gtk.ScrolledWindow()
    s.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    s.set_kinetic_scrolling(False)
    s.add(widget)
    return s


def color(value):
    c = Gdk.RGBA()
    c.parse(value)
    return c


class Pocket:
    def __init__(self, root):
        self.root = root.resolve()
        self.x = display.Display()
        self.win = Gtk.Window(title="NEXA Pocket")
        self.win.set_decorated(False)
        self.win.set_default_size(480, 320)
        self.tall = False
        self.root_window = self.x.screen().root
        self.request = self.x.intern_atom("_NEXA_WIDTH")
        self.ready = self.x.intern_atom("_NEXA_READY")
        self.announced = 0
        self.win.connect("destroy", lambda *_: Gtk.main_quit())
        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, 800)
        self.page = "Home"
        self.shift = self.symbols = self.ctrl = False
        self.player = None
        self.receiver = None
        self.pulse = self.x.intern_atom("_NEXA_PULSE")
        self.web = None
        self.term = None
        self.auth = None
        self.cpu = None
        self.path = self.root
        shell = box(True)
        self.win.add(shell)
        self.header = add(shell, style(box(False, 8), "head"))
        self.header.set_size_request(-1, 28)
        self.title = add(self.header, label("NEXA", "brand"))
        self.state = add(self.header, label("", "muted"), True)
        self.state.set_ellipsize(Pango.EllipsizeMode.END)
        self.time = add(self.header, label("", "mono"))
        # Leave the upper right clear for the panel-local Standard 2s button.
        self.time.set_margin_end(164)
        self.stack = add(shell, Gtk.Stack(), True)
        self.stack.set_homogeneous(False)
        self.keys = add(shell, box(True, 2))
        self.keys.set_no_show_all(True)
        nav = add(shell, box(False, 1))
        nav.set_homogeneous(True)
        for text, fn in [
            ("Back", self.back),
            ("Home", lambda: self.go("Home")),
            ("Keys", self.toggle),
            ("Recent", self.recent),
        ]:
            add(nav, button(text, fn, "nav", 42), True)
        self.recent_page = "Terminal"
        self.win.show_all()
        self.go("Home")
        self.win.move(0, 0)
        self.tick()
        GLib.timeout_add_seconds(1, self.tick)
        GLib.timeout_add(75, self.layout)

    def layout(self):
        prop = self.root_window.get_full_property(self.request, Xatom.CARDINAL)
        w = 320 if prop and list(prop.value) == [320] else 480
        size = (w, 800 - w)
        if self.tall != (w == 320):
            self.tall = w == 320
            if self.receiver:
                self.picture.clear()
                self.last_picture = 0
            self.announced = 0
            home = self.stack.get_child_by_name("Home")
            if home:
                home.destroy()
                home = self.home()
                self.stack.add_named(home, "Home")
                home.show_all()
                self.stack.set_visible_child_name(self.page)
            self.state.set_visible(not self.tall)
            if self.page == "Home":
                self.title.set_text("NEXA" if self.tall else "NEXA   /   Pocket")
            if self.keys.get_visible():
                self.keyboard()
            self.win.resize(*size)
            self.win.move(0, 0)
        if tuple(self.win.get_size()) != size:
            self.win.resize(*size)
        if tuple(self.win.get_position()) != (0, 0):
            self.win.move(0, 0)
        if (
            self.announced != w
            and tuple(self.win.get_size()) == size
            and tuple(self.win.get_position()) == (0, 0)
        ):
            self.root_window.change_property(self.ready, Xatom.CARDINAL, 32, [w])
            self.x.flush()
            self.announced = w
        return True

    def home(self):
        grid = Gtk.Grid(
            column_spacing=8,
            row_spacing=8,
            column_homogeneous=True,
            row_homogeneous=True,
        )
        grid.set_border_width(10)
        cols = 2 if self.tall else 4
        for i, (title, icon, tint) in enumerate(APPS):
            group = box(True, 7)
            group.set_valign(Gtk.Align.CENTER)
            image = Gtk.Image.new_from_icon_name(
                icon + "-symbolic", Gtk.IconSize.DIALOG
            )
            image.set_pixel_size(33)
            add(group, style(image, tint))
            add(group, label(title))
            grid.attach(
                button(group, lambda t=title: self.go(t), "tile"),
                i % cols,
                i // cols,
                1,
                1,
            )
        return grid

    def go(self, page):
        if self.auth is not None:
            return
        if self.page != "Home":
            self.recent_page = self.page
        self.stop_view()
        self.page = page
        self.keys.hide()
        self.shift = self.symbols = self.ctrl = False
        view = self.stack.get_child_by_name(page)
        if view is None:
            view = getattr(self, page.lower())()
            self.stack.add_named(view, page)
            view.show_all()
        self.stack.set_visible_child(view)
        self.title.set_text(
            ("NEXA" if self.tall else "NEXA   /   Pocket") if page == "Home" else page
        )
        self.state.set_text("Radxa Zero 3W" if page == "Home" else "Pocket")
        if page == "Wifi":
            self.refresh_wifi()
        if page == "Files":
            self.list_files(self.path)
        if page in ("Terminal", "Notes"):
            (self.term if page == "Terminal" else self.note).grab_focus()
            self.keyboard()
        if page == "Browser":
            self.address.grab_focus()
            self.address.set_position(-1)
            self.keyboard()
        self.tick()

    def back(self):
        if self.auth is not None:
            self.auth.feed_child(b"\x03")
            return
        if self.keys.get_visible():
            self.keys.hide()
        elif self.page == "Files" and self.path != self.root:
            self.list_files(self.path.parent)
        elif self.page == "Browser" and self.web.can_go_back():
            self.web.go_back()
        else:
            self.go("Home")

    def recent(self):
        self.go(self.recent_page if self.page == "Home" else "Home")

    def toggle(self):
        if self.keys.get_visible():
            self.keys.hide()
        elif self.page == "Wifi":
            if self.auth is not None:
                self.keyboard()
        elif self.page == "Phone":
            self.phone_keys()
        elif self.page in ("Terminal", "Browser", "Notes"):
            self.keyboard()
        else:
            self.go("Terminal")

    def keyboard(self):
        for ch in self.keys.get_children():
            ch.destroy()
        rows = (
            ["1234567890", "-/:;@_+?!#", list(".,=()[]|") + ["Del"]]
            if self.symbols
            else ["qwertyuiop", "asdfghjkl", ["Shift"] + list("zxcvbnm") + ["Del"]]
        )
        if self.symbols:
            rows[1] = list(rows[1]) + ["More"]
        if self.symbols and self.shift:
            rows = [
                list("~`<>$%*^&") + ["More"],
                list('\\"{}') + [chr(39)] + ["Esc", "Tab", "Up"],
                ["Left", "Down", "Right", "Del"],
            ]
        rows.append(
            ["ABC" if self.symbols else "123", "Ctrl", "Space", "/", ".", "Enter"]
        )
        for keys in rows:
            line = add(self.keys, box(False, 2))
            line.set_homogeneous(not self.symbols)
            for c in keys:
                if self.shift and not self.symbols and len(c) == 1:
                    c = c.upper()
                active = (
                    c == "Enter"
                    or c == "Ctrl"
                    and self.ctrl
                    or c == "Shift"
                    and self.shift
                )
                add(
                    line,
                    button(
                        c,
                        lambda k=c: self.key(k),
                        "keyactive" if active else "key",
                        32 if self.tall else 25,
                    ),
                    True,
                )
        for line in self.keys.get_children():
            line.show_all()
        self.keys.show()

    def key(self, k):
        if k in ("Shift", "More", "Ctrl", "123", "ABC"):
            if k == "Ctrl":
                self.ctrl = not self.ctrl
            elif k in ("Shift", "More"):
                self.shift = not self.shift
            else:
                self.symbols = not self.symbols
                self.shift = False
            self.keyboard()
            return
        ch = {
            "Del": "\x7f",
            "Enter": "\r",
            "Tab": "\t",
            "Space": " ",
            "Esc": "\x1b",
            "Left": "\x1b[D",
            "Right": "\x1b[C",
            "Up": "\x1b[A",
            "Down": "\x1b[B",
        }.get(k, k)
        if self.page == "Wifi" and self.auth is None:
            return
        if self.page in ("Terminal", "Wifi"):
            if self.ctrl and len(ch) == 1 and ch.isalpha():
                ch = chr(ord(ch.upper()) - 64)
            target = self.auth if self.page == "Wifi" else self.term
            target.feed_child(ch.encode())
        else:
            special = {
                "Del": "BackSpace",
                "Enter": "Return",
                "Space": "space",
                "Esc": "Escape",
            }
            sym = ord(k) if len(k) == 1 else XK.string_to_keysym(special.get(k, k))
            keycode = self.x.keysym_to_keycode(sym)
            if not keycode:
                return
            mods = []
            if self.x.keycode_to_keysym(keycode, 1) == sym:
                mods.append("Shift_L")
            if self.ctrl:
                mods.append("Control_L")
            codes = [self.x.keysym_to_keycode(XK.string_to_keysym(v)) for v in mods] + [
                keycode
            ]
            for v in codes:
                xtest.fake_input(self.x, X.KeyPress, v)
            for v in reversed(codes):
                xtest.fake_input(self.x, X.KeyRelease, v)
            self.x.sync()
        if self.ctrl or (self.shift and not self.symbols):
            self.ctrl = False
            self.shift = False
            self.keyboard()

    def terminal(self):
        t = self.term = Vte.Terminal()
        t.set_font(Pango.FontDescription("DejaVu Sans Mono 10"))
        t.set_color_background(color("#0a151e"))
        t.set_color_foreground(color("#bcf3e6"))
        t.set_scrollback_lines(1000)
        t.set_size(26, 4)
        t.connect("button-release-event", self.request_keys)
        t.connect("child-exited", self.end_term)
        t.spawn_async(
            Vte.PtyFlags.DEFAULT,
            str(self.root),
            # Only the requested terminal gets a separate user PTY. The display,
            # web view and driver retain their service restrictions. Never run
            # a privileged shell or forward a password as a command argument.
            [
                "/usr/bin/systemd-run",
                "--user",
                "--quiet",
                "--wait",
                "--collect",
                "--pty",
                "--same-dir",
                "--property=PartOf=nexa-view.service",
                "--property=UMask=0077",
                "--setenv=TERM=xterm-256color",
                "--setenv=DISPLAY",
                "--setenv=XAUTHORITY",
                "/bin/bash",
                "-i",
            ],
            None,
            GLib.SpawnFlags.DEFAULT,
            None,
            None,
            -1,
            None,
            None,
            None,
        )
        return t

    def end_term(self, term, *_):
        if self.page == "Terminal":
            self.go("Home")
        term.destroy()
        self.term = None

    def request_keys(self, *_):
        if not self.keys.get_visible():
            GLib.idle_add(self.keyboard)
        return False

    def browser(self):
        panel = box(True, 2)
        bar = add(panel, box(False, 3))
        self.address = add(bar, Gtk.Entry(), True)
        self.address.set_placeholder_text("https://...")
        self.address.set_text("https://")
        self.address.connect("activate", lambda *_: self.browse())
        self.address.connect("button-release-event", self.request_keys)
        add(bar, button(" Mở ", self.browse, "action", 34))
        self.web = add(
            panel,
            WebKit2.WebView.new_with_context(WebKit2.WebContext.new_ephemeral()),
            True,
        )
        self.web.set_zoom_level(0.75)
        self.web.set_background_color(color("#10232f"))
        self.web.connect(
            "notify::uri", lambda w, *_: self.address.set_text(w.get_uri() or "")
        )
        self.web.connect("button-release-event", self.web_focus)
        return panel

    def web_focus(self, *_):
        GLib.timeout_add(180, self.check_editable)
        return False

    def check_editable(self):
        if self.page == "Browser":
            check = "!!document.activeElement && (document.activeElement.isContentEditable || ['INPUT','TEXTAREA'].includes(document.activeElement.tagName))"
            self.web.evaluate_javascript(
                check, -1, None, None, None, self.editable, None
            )
        return False

    def editable(self, web, result, _):
        try:
            if (
                web.evaluate_javascript_finish(result).to_boolean()
                and self.page == "Browser"
            ):
                self.request_keys()
        except GLib.Error:
            pass

    def browse(self):
        url = self.address.get_text().strip()
        if not url:
            return
        if "://" not in url:
            url = "https://" + url
        try:
            parts = urlsplit(url)
            if (
                parts.scheme not in ("https", "http")
                or not parts.hostname
                or parts.username
            ):
                raise ValueError
        except ValueError:
            self.state.set_text("URL không hợp lệ")
            return
        self.keys.hide()
        self.web.grab_focus()
        self.web.load_uri(url)

    def notes(self):
        page = box(True, 2)
        bar = add(page, box(False, 4))
        self.saved = add(bar, label("Ghi chú mới", "muted"), True)
        self.saved.set_ellipsize(Pango.EllipsizeMode.END)
        add(bar, button(" Lưu bản mới ", self.save, "action", 32))
        self.note = Gtk.TextView()
        self.note.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.note.connect("button-release-event", self.request_keys)
        add(page, scrolling(self.note), True)
        return page

    def save(self):
        b = self.note.get_buffer()
        text = b.get_text(*b.get_bounds(), True)
        if not text:
            return
        f = self.root / datetime.now().strftime("Nexa-%Y%m%d-%H%M%S-%f.txt")
        try:
            with f.open("x", encoding="utf8") as out:
                out.write(text)
            b.set_modified(False)
            self.saved.set_text("Đã lưu trong Files")
        except OSError:
            self.saved.set_text("Không thể lưu")

    def files(self):
        self.listing = box(True, 3)
        return scrolling(self.listing)

    def list_files(self, folder):
        for w in self.listing.get_children():
            w.destroy()
        try:
            if not folder.resolve().is_relative_to(self.root):
                return
            items = sorted(
                (
                    f
                    for f in folder.iterdir()
                    if not f.name.startswith(".") and not f.is_symlink()
                ),
                key=lambda f: (not f.is_dir(), f.name.lower()),
            )
            self.path = folder
            if folder != self.root:
                add(
                    self.listing,
                    button("..   Thư mục cha", lambda: self.list_files(folder.parent)),
                )
            for f in items[:200]:
                title = label(("▸  " if f.is_dir() else "    ") + f.name)
                title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                title.set_xalign(0)
                add(
                    self.listing,
                    button(title, lambda path=f: self.open_file(path), height=44),
                )
            if not items:
                add(self.listing, label("Thư mục trống"))
        except OSError:
            add(self.listing, label("Không đọc được thư mục"))
        self.listing.show_all()

    def open_file(self, f):
        try:
            if f.is_symlink() or not f.resolve().is_relative_to(self.root):
                return
            if f.is_dir():
                self.list_files(f)
                return
            if not f.is_file():
                return
            if f.suffix.lower() in (".flac", ".wav", ".ogg", ".mp3", ".m4a"):
                self.go("Music")
                self.play(f)
                return
            if (
                hasattr(self, "note")
                and self.note.get_buffer().get_modified()
                and self.note.get_buffer().get_char_count()
            ):
                self.state.set_text("Lưu ghi chú trước khi mở")
                return
            if f.stat().st_size > 131072:
                raise ValueError
            text = f.read_text(encoding="utf8")
            if "\x00" in text:
                raise ValueError
            self.go("Notes")
            self.keys.hide()
            self.note.get_buffer().set_text(text)
            self.note.get_buffer().set_modified(False)
            self.saved.set_text("Bản sao - " + f.name[:16])
        except (OSError, ValueError):
            self.state.set_text("Chỉ mở văn bản nhỏ và nhạc")

    def music(self):
        Gst.init(None)
        self.player = Gst.ElementFactory.make("playbin", None)
        panel = box(True, 10)
        panel.set_border_width(14)
        self.track = add(panel, label("Chọn tệp nhạc từ Files", "aqua"), True)
        self.track.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        bar = add(panel, box(False, 5))
        for title, act in [
            ("Files", lambda: self.go("Files")),
            ("Phát", lambda: self.play_state(Gst.State.PLAYING)),
            ("Tạm dừng", lambda: self.play_state(Gst.State.PAUSED)),
            ("Dừng", lambda: self.play_state(Gst.State.NULL)),
        ]:
            add(bar, button(title, act, height=46), True)
        if self.player:
            bus = self.player.get_bus()
            bus.add_signal_watch()
            bus.connect("message::error", self.music_error)
        return panel

    def play_state(self, state):
        if self.player:
            self.player.set_state(state)

    def play(self, file):
        if not self.player:
            return
        self.play_state(Gst.State.NULL)
        self.track.set_text(file.name)
        self.player.props.uri = file.as_uri()
        self.play_state(Gst.State.PLAYING)

    def music_error(self, *_):
        self.play_state(Gst.State.NULL)
        self.track.set_text("Kiểm tra tệp và đầu ra âm thanh")

    def clock(self):
        self.face = label("")
        return self.face

    def settings(self):
        panel = box(True, 5)
        panel.set_border_width(6)
        links = add(panel, box(False, 4))
        self.wifi_button = add(
            links, button("Wi-Fi Radxa", lambda: self.go("Wifi"), "action", 44), True
        )
        self.bt_button = add(
            links, button("Bluetooth", lambda: self.go("Bluetooth"), "action", 44), True
        )
        self.phone_button = add(
            links, button("Phone", lambda: self.go("Phone"), "action", 44), True
        )
        add(panel, label("Cỡ chữ Terminal", "brand"))
        bar = add(panel, box(False, 4))
        bar.set_homogeneous(True)
        for size in (9, 10, 12):
            add(bar, button(str(size) + " pt", lambda n=size: self.font(n)), True)
        add(
            panel,
            label(
                "Giữ để nhấp phải  /  Vuốt dọc để cuộn\nGiữ rồi kéo để di chuyển  /  Keys để gõ\nGiữ Standard 2 giây rồi thả để thoát",
                "muted",
            ),
            True,
        )
        return panel

    def bluetooth(self):
        panel = box(True, 5)
        bar = add(panel, box(False, 4))
        self.bt_scan = add(
            bar,
            button("Quét tai nghe (8s)", lambda: self.audio_task(True), "action"),
            True,
        )
        add(bar, button("Đã lưu / gần đây", lambda: self.audio_task(False)), True)
        self.bt_status = add(panel, label("Bật ghép đôi tai nghe, rồi quét.", "muted"))
        self.bt_status.set_ellipsize(Pango.EllipsizeMode.END)
        self.bt_devices = box(True, 4)
        add(panel, scrolling(self.bt_devices), True)
        self.bt_busy = False
        return panel

    def clear_devices(self):
        for child in self.bt_devices.get_children():
            child.destroy()

    def confirm_audio(self, addr, name, paired):
        self.clear_devices()
        self.bt_status.set_text(name + " • " + addr[-5:])
        caption = "Kết nối" if paired else "Ghép đôi"
        add(
            self.bt_devices,
            button(
                caption + " và dùng cho âm thanh",
                lambda: self.audio_task(False, addr),
                "action",
                48,
            ),
        )
        add(self.bt_devices, button("Hủy", lambda: self.audio_task(False)))
        self.bt_devices.show_all()

    def audio_task(self, scan, addr=None):
        if self.bt_busy:
            return
        self.bt_busy = True
        self.clear_devices()
        self.bt_status.set_text(
            "Đang kết nối..." if addr else "Tìm thiết bị âm thanh..."
        )

        def finish(devices, error):
            self.bt_busy = False
            if error:
                self.bt_status.set_text("Chưa kết nối. Kiểm tra Bluetooth, thử lại.")
            elif addr:
                self.bt_status.set_text("A2DP sẵn sàng. Phát lại nhạc trong Music.")
            else:
                self.bt_status.set_text(
                    "Chọn tai nghe" if devices else "Chưa thấy tai nghe. Thử quét lại."
                )
                for mac, name, paired, connected in devices:
                    suffix = " • Đã nối" if connected else " • Đã lưu" if paired else ""
                    text = label(name + "  " + mac[-5:] + suffix)
                    text.set_ellipsize(Pango.EllipsizeMode.END)
                    add(
                        self.bt_devices,
                        button(
                            text,
                            lambda a=mac, n=name, p=paired: self.confirm_audio(a, n, p),
                            height=46,
                        ),
                    )
                self.bt_devices.show_all()
            return False

        def worker():
            try:
                if addr:
                    pocket_media.connect_audio(addr)
                    devices = []
                else:
                    devices = pocket_media.inventory(scan)
            except Exception:  # noqa: BLE001 - suppress backend errors containing device identifiers
                GLib.idle_add(finish, [], True)
            else:
                GLib.idle_add(finish, devices, False)

        threading.Thread(target=worker, daemon=True).start()

    def phone(self):
        panel = box(True, 3)
        self.chooser = add(panel, box(True, 1), True)
        add(self.chooser, label("Chỉ xem • Cùng Wi-Fi riêng", "brand"))
        self.apple_button = add(
            self.chooser,
            button("iPhone  /  AirPlay", lambda: self.start_view(None), "action"),
        )
        self.phone_url = add(self.chooser, Gtk.Entry())
        self.phone_url.set_max_length(128)
        self.phone_url.set_text("rtsp://")
        self.phone_url.connect("button-release-event", self.phone_keys)
        self.android_button = add(
            self.chooser,
            button(
                "Android  /  RTSP H.264",
                lambda: self.start_view(self.phone_url.get_text()),
                "action",
            ),
        )
        self.phone_hint = add(
            self.chooser, label("ScreenStream: nhập URL rồi kết nối.", "muted")
        )
        self.phone_hint.set_ellipsize(Pango.EllipsizeMode.END)
        self.viewer = add(panel, box(True, 2), True)
        self.picture = add(self.viewer, Gtk.Image(), True)
        self.picture.set_valign(Gtk.Align.CENTER)
        self.waiting = add(self.viewer, label("", "aqua"))
        add(self.viewer, button("Dừng phản chiếu", self.stop_view))
        self.viewer.show_all()
        self.viewer.set_no_show_all(True)
        self.viewer.hide()
        return panel

    def phone_keys(self, *_):
        if self.receiver is None:
            self.phone_url.grab_focus()
            self.symbols = True
            self.keyboard()
        return False

    def panel_active(self):
        prop = self.root_window.get_full_property(self.pulse, Xatom.CARDINAL)
        if not prop or prop.format != 32 or len(prop.value) != 2:
            return False
        tick = (int(prop.value[0]) << 32) | int(prop.value[1])
        return tick > 0 and 0 <= time.monotonic() - tick < 8

    def start_view(self, url):
        self.keys.hide()
        if self.receiver or not self.panel_active():
            return
        try:
            self.receiver = pocket_media.Receiver(url)
        except (ValueError, OSError):
            self.phone_hint.set_text("Kiểm tra địa chỉ RTSP hoặc bộ nhận.")
            return
        self.chooser.hide()
        self.viewer.show()
        self.waiting.set_text(
            "NEXA Pocket • Mã: " + self.receiver.code
            if url is None
            else "Đang chờ hình từ Android..."
        )
        self.waiting.show()
        self.last_picture = 0
        GLib.timeout_add(150, self.update_view, self.receiver)

    def update_view(self, rx):
        if self.receiver is not rx:
            return False
        if rx.expired() or not self.panel_active():
            self.stop_view()
            self.phone_hint.set_text("Đã dừng. Kiểm tra Wi-Fi và nguồn phát.")
            return False
        raw = rx.frame
        if raw is not None and self.last_picture != rx.last:
            self.last_picture = rx.last
            self.waiting.hide()
            side = pocket_media.SIDE
            image = Image.frombytes("RGB", (side, side), raw)
            # Remove only symmetric black bars from the fixed square transport.
            rect = image.getbbox()
            if rect:
                x, y, u, v = rect
                x, y = min(x, side - u), min(y, side - v)
                if x == 0 or y == 0:
                    image = image.crop((x, y, side - x, side - y))
            image.thumbnail((312, 352) if self.tall else (472, 194))
            pix = GdkPixbuf.Pixbuf.new_from_bytes(
                GLib.Bytes.new(image.tobytes()),
                GdkPixbuf.Colorspace.RGB,
                False,
                8,
                image.width,
                image.height,
                3 * image.width,
            )
            self.picture.set_from_pixbuf(pix)
        return True

    def stop_view(self):
        if self.receiver is not None:
            rx, self.receiver = self.receiver, None
            self.picture.clear()
            self.waiting.set_text("")
            self.viewer.hide()
            self.chooser.show()
            rx.stop()

    def wifi(self):
        self.wifi_panel = box(True, 3)
        self.aps = box(True, 3)
        self.wifi_list = box(True, 4)
        bar = add(self.wifi_list, box(False, 4))
        add(bar, button("Cập nhật", self.refresh_wifi), True)
        add(bar, button("Quét (sudo)", lambda: self.ask_wifi(None, "Quét Wi-Fi")), True)
        self.wifi_hint = add(self.wifi_list, label("", "muted"))
        add(self.wifi_list, scrolling(self.aps), True)
        add(self.wifi_panel, self.wifi_list, True)
        return self.wifi_panel

    def refresh_wifi(self, message="Chọn mạng để kết nối"):
        if self.auth is not None:
            return
        for row in self.aps.get_children():
            row.destroy()
        self.wifi_hint.set_text(message)
        try:
            rows = pocket_wifi.networks()
        except (ImportError, ValueError, GLib.Error, OSError):
            rows = []
        if not rows:
            add(self.aps, label("Chưa có mạng. Thử Quét (sudo)."))
        for active, strength, name, bssid, locked in rows:
            state = "Đã nối" if active else ("Khóa" if locked else "Mở")
            text = label(f"{state}   {strength}%   {name}", "aqua" if active else "")
            text.set_ellipsize(Pango.EllipsizeMode.END)
            text.set_xalign(0)
            row = add(
                self.aps,
                button(text, lambda b=bssid, n=name: self.ask_wifi(b, n), height=42),
            )
            row.set_sensitive(not active)
        self.aps.show_all()

    def ask_wifi(self, bssid, name):
        if self.auth is not None:
            return
        for row in self.aps.get_children():
            row.destroy()
        self.wifi_hint.set_text("Cần mật khẩu Linux. Back để hủy khi gõ.")
        title = add(self.aps, label(name, "brand"))
        title.set_ellipsize(Pango.EllipsizeMode.END)
        if bssid:
            add(self.aps, label("Đổi mạng có thể ngắt SSH. USB vẫn chạy.", "muted"))
        self.confirm = add(
            self.aps,
            button(
                "Kết nối" if bssid else "Quét ngay",
                lambda: self.run_wifi(bssid),
                "action",
            ),
        )
        add(self.aps, button("Hủy", self.refresh_wifi))
        self.aps.show_all()

    def run_wifi(self, bssid):
        if self.auth is not None or self.page != "Wifi":
            return
        cmd = pocket_wifi.command(bssid)
        self.wifi_list.hide()
        t = self.auth = add(self.wifi_panel, Vte.Terminal(), True)
        t.set_font(Pango.FontDescription("DejaVu Sans Mono 9"))
        t.set_scrollback_lines(0)
        t.set_size(24, 4)
        t.connect(
            "child-exited", lambda term, status: self.end_wifi(term, status, bssid)
        )
        t.show()
        t.grab_focus()
        self.shift = self.ctrl = self.symbols = False
        self.keyboard()

        def spawned(term, pid, error, *_):
            if error:
                self.end_wifi(term, 1, bssid)

        t.spawn_async(
            Vte.PtyFlags.DEFAULT,
            str(self.root),
            cmd,
            None,
            GLib.SpawnFlags.DEFAULT,
            None,
            None,
            -1,
            None,
            spawned,
            None,
        )

    def end_wifi(self, term, status, bssid):
        if term is not self.auth:
            return
        self.auth = None
        self.keys.hide()
        term.destroy()
        self.wifi_list.show()
        if status:
            self.refresh_wifi("Đã hủy hoặc không thành công")
        elif bssid:
            self.refresh_wifi("Đã kết nối")
        else:
            self.refresh_wifi("Đã yêu cầu quét...")

            def finish():
                if (
                    self.page == "Wifi"
                    and self.auth is None
                    and self.wifi_hint.get_text() == "Đã yêu cầu quét..."
                ):
                    self.refresh_wifi()
                return False

            GLib.timeout_add(3500, finish)

    def font(self, n):
        self.go("Terminal")
        self.term.set_font(Pango.FontDescription("DejaVu Sans Mono " + str(n)))

    def monitor(self):
        self.meter = label("", "mono")
        self.meter.set_line_wrap(True)
        self.meter.set_max_width_chars(32)
        return self.meter

    def tick(self):
        now = datetime.now().astimezone()
        self.time.set_text(now.strftime("%H:%M"))
        if self.page == "Clock":
            self.face.set_markup(
                now.strftime(
                    '<span size="46000" foreground="#87efdb">%H:%M:%S</span>\n       %d / %m / %Y     %Z'
                )
            )
        if self.page == "Monitor":
            mem = {
                l.split(":")[0]: int(l.split()[1])
                for l in Path("/proc/meminfo").read_text().splitlines()
                if ":" in l
            }
            cpu = list(
                map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9])
            )
            total = sum(cpu)
            idle = sum(cpu[3:5])
            util = "..."
            if self.cpu and total > self.cpu[0]:
                util = (
                    f"{100 * (1 - (idle - self.cpu[1]) / (total - self.cpu[0])):.0f}%"
                )
            self.cpu = (total, idle)
            disk = shutil.disk_usage("/")
            try:
                temp = (
                    str(
                        int(Path("/sys/class/thermal/thermal_zone0/temp").read_text())
                        // 1000
                    )
                    + " C"
                )
            except (OSError, ValueError):
                temp = "--"
            self.meter.set_text(
                f"Radxa Zero 3W     Linux {os.uname().machine}\n\nCPU       {util}      {temp}\n\nRAM       {(mem['MemTotal'] - mem['MemAvailable']) // 1024} / {mem['MemTotal'] // 1024} MiB\n\nDisk      {disk.used / 2**30:.1f} / {disk.total / 2**30:.1f} GiB"
            )
        return True


if __name__ == "__main__":
    Pocket(Path.home())
    Gtk.main()

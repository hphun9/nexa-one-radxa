# NEXA Pocket 0.9.8 - Radxa Zero 3W

1. Use the matching `0.9.8-portrait` Standard firmware from `feat/usb-mirror-double-tap`. Power the Radxa separately on USB-C 1 and connect the panel via a data cable to USB-C 2 (HOST).
2. Select **Radxa USB**. Tap Terminal for a real bash session. Use **Keys** for the on-screen keyboard, **Back** to hide it, **Home** for the launcher and **Recent** to reopen the last app from Home. To return to Standard, hold **Standard 2s** in the top right until it says **Thả tay**, then lift your finger. The 120x28 control lives on the panel and works even when the connection drops. Holding BOOT for 3 seconds also works. Leaving does not terminate or log out of Linux.
3. Tap to click or double tap for two clicks, hold 550 ms for right click. Swipe vertically to scroll. Drag horizontally or hold then move for a vertical drag. Gestures are delivered on release. App behavior depends on its controls. Keyboard: 123 / More for symbols and arrows. Browser accepts web addresses; limited space and some sites may require scrolling.
4. Files lists up to 200 non-hidden entries per folder under the user's home (skips symlinks). Open small UTF-8 text as a copy in Notes. Saving creates a new file in Home, never replaces the original. Music uses Linux audio output, not the panel speaker. Settings adjusts Terminal text. Monitor and Clock use Linux data and its timezone.

5. Terminal runs as the desktop user on a separate `systemd-run --user --pty` session, not root. The driver, UI and browser retain `NoNewPrivileges=true`. Normal sudo policy applies; this does not configure sudoers or store passwords. An authorized user can test with `sudo -k whoami` and enter the Linux password locally (no echo). Run `sudo -k` and `exit` before leaving. Switching to Standard does not revoke cached credentials.

6. Tap the rotate icon beside **Standard 2s**. The same running Pocket window changes between 480x320 and 320x480 without restarting Terminal or Notes. Landscape uses a 106 px keyboard. Press **Keys** to hide or show it.
7. **Settings > Wi-Fi Radxa** shows visible networks from NetworkManager on wlan0. **Cập nhật** reads the cache. **Quét (sudo)** requests a fresh scan. Tap a network and confirm **Kết nối** to switch. Wait for each prompt before typing: first the Linux sudo password, then the Wi-Fi password if requested. Use Enter after each, Back to interrupt. NetworkManager can save connection profiles. Changing networks can interrupt SSH but Pocket uses USB, not Wi-Fi. Intended for visible personal networks, not enterprise setup. Never enter passwords into a chat.

8. **Settings > Bluetooth**: put a Classic A2DP headset in pairing mode, tap **Quét tai nghe (8s)**, select the device by name and address suffix, then confirm. This pairs the device and changes the Linux default audio output only after checking the A2DP sink. Start or restart playback in Music. No automatic pairing, no microphone support, no Bluetooth audio from standalone Standard. Use headphones supporting Just Works; a PIN or passkey prompt requires separate Bluetooth setup.
9. **Settings > Phone**: use a trusted private LAN. This screen is view-only, without phone input or audio. On iPhone, tap **iPhone / AirPlay**, then open Screen Mirroring and select **NEXA Pocket**. Enter the temporary password displayed on the panel. For Android, start ScreenStream in **RTSP server** mode with H.264, type its full `rtsp://` private IPv4 address, port (1024-65535) and path into Pocket, then tap **Android / RTSP H.264**. No account, URL credentials, query string, USB debugging, or device control. Android RTSP is unencrypted; use only a trusted sender/network and stop sharing on the phone when done. The USB link is intended for light use rather than smooth video; protected content may be blank.

Tap **Dừng phản chiếu**, Back or Home to stop the receiver. Leaving Pocket ends reception when the driver reports an inactive panel, or after the USB heartbeat expires. Receiver startup times out if no frames arrive. No incoming stream is recorded. Never test with private content.

If the panel is busy rendering a map, a delayed USB reply no longer makes Pocket close and reopen the port. The driver pauses touch delivery and waits for a fresh, read-only `SLEEP` status before polling the view again. This query does not put the panel to sleep. A physical disconnect still requires reconnection.

## Optional media runtime

Use BlueZ, python3-dbus, PipeWire with WirePlumber, pipewire-pulse, libspa-0.2-bluetooth and pulseaudio-utils (`pactl`). Phone requires python3-pil, Avahi and GStreamer tools, base/good/bad plugins and libav, including `rtspsrc`, `rtph264depay`, `h264parse`, `avdec_h264` and `fdsink`. Build upstream FDH2/UxPlay v1.73.7 for the system architecture and install the executable at `~/.local/lib/nexa-media-098/uxplay` with its runtime libraries accessible. An optional private `pactl` can live alongside it. Only use files owned by the service user. Neither binary is bundled here. Do not run a parallel receiver or mark the display service privileged.

**Alpha USB setup (optional, macOS):** keep `alpha_link.py` alongside `nexa_mirror.py`. With the private Pocket service active, return to Standard, choose Alpha > API > Nhận USB, then run `python3 alpha_mac.py YOUR_SSH_ALIAS` on the Mac (Python 3.9+, trusted host key, SSH key or existing `--socket` required). Paste a **new** restricted project key only into the masked local dialog. The driver transfers a single draft using the existing paired serial connection. Never send keys through chat or command arguments. The USB hop is plaintext. Review the OpenAI endpoint and audio model on the panel. Choose Lưu for unencrypted NVS (including future flash backups) or Dùng tạm for the current session only. Only persistent saves produce a SAVED acknowledgment. The setup tool does not test or bill an API request. If you used the clipboard, clear it and any clipboard manager history. The physical window expires in 90 seconds.

**Trust boundary:** The paired device controls a real desktop as the service user, including a shell. This is not kiosk isolation. USB pairing is a serial filter, not authentication or encryption. Use only trusted hardware, keep it secure, and close sensitive sessions yourself. The driver accepts bounded gestures, not shell commands. The private Xvfb display is `:91` with a 480x480 backing surface and a 480x320 or 320x480 viewport. A custom `NEXA_DISPLAY` is view-only. No HDMI or Wayland capture. 6 fps is a ceiling, not a benchmark. Do not run the legacy companion concurrently.

## Install on Debian as the desktop user

Use a clean checkout of this branch in `~/nexa-view-driver`. Install `network-manager gir1.2-nm-1.0 sudo xvfb xauth x11-xserver-utils openbox python3-pil python3-serial python3-xlib python3-gi gir1.2-gtk-3.0 gir1.2-vte-2.91 gir1.2-webkit2-4.1 gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good adwaita-icon-theme fonts-dejavu-core` with apt. The user needs dialout membership and a systemd user manager. Enable user lingering if required for headless boot. Identify the USB serial with `python3 -m serial.tools.list_ports -v` (VID:PID 303a:1001).

```sh
cd ~/nexa-view-driver && python3 -B -m unittest test_mirror test_media
mkdir -p ~/.config/systemd/user
install -m 600 nexa-view.service ~/.config/systemd/user/nexa-view.service
# Create ~/.config/nexa-view.env with NEXA_USB_SERIAL set to the exact device serial.
# Optional: set NEXA_DISPLAY=:0 and XAUTHORITY to your own existing X11 session instead.
systemctl --user daemon-reload
systemctl --user disable --now nexa.service  # only if the old companion is installed
systemctl --user enable --now nexa-view.service
journalctl --user -u nexa-view.service -n 15
```

Do not commit the pairing file. For another X11 desktop, only use a display you want mirrored in its entirety. Stop the service before using the same serial device for maintenance. Rollback: `systemctl --user disable --now nexa-view.service` then `systemctl --user enable --now nexa.service` if previously installed.

## Wire format

The host polls `NEXA_CMD:VIEW`. `NEXA_RESP:VIEW 1 session last` contains decimal IDs. Session zero means do not capture. Only one frame may be outstanding. Send `MXB session id size`, `MXD base64` lines (at most 1920 decoded bytes each), then `MXE id`. Size is compressed bytes. One zlib stream per RGB565 little-endian frame. Bit 30 of the session selects portrait (320x480), otherwise landscape (480x320); both are 307200 bytes. End response is the same status; the last ID changes only on a displayed frame. No screenshot is saved. A lost link clears the image after 4.5 seconds.

Pocket may send up to eight `NEXA_RESP:TOUCH session kind x y endX endY` lines before the VIEW response. Only apply C (click), R (right), D (drag) or S (scroll) on a matching active session with a frame. No touch injection into a custom display.

## Legacy companion documentation (not the USB view driver)


This Python 3 service runs headlessly on a Radxa Zero 3W. It exchanges newline-delimited JSON over the ESP32-S3 native USB Serial/JTAG CDC port. The [firmware](https://github.com/hphun9/nexa-one-firmware) renders the interface locally. **Vietnam Map and rotation work with the Radxa powered off.** The daemon has no map assets, GPS requirements or tile server.

## Monitor setup

Use the existing Debian installation. Run from this repository root as an unprivileged user with serial access. If a service already owns the port, stop it before a manual session. Never run two readers or a flash tool concurrently.

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/python -c "import psutil" || .venv/bin/python -m pip install 'psutil>=5.9'
.venv/bin/python -m unittest radxa_daemon.test_daemon -v
.venv/bin/python -c 'from radxa_daemon.device import usb_port; print(usb_port())'
```

Check the device identity locally. Use the serial returned by the last command to track the same board across port renumbering.

```bash
read -r -p 'ESP USB serial: ' NEXA_USB_ID
.venv/bin/python -m radxa_daemon --usb-id "$NEXA_USB_ID"
```

The foreground process should log `usb_open`, `hello` and `telemetry_started`. Open **Radxa → Mon**. CPU and RAM require psutil. Temperature can be unavailable. Network indicates local link state, with a sysfs fallback when socket queries are restricted. It does not indicate internet access.

## Optional user service

The supplied unit uses `~/nexa-one-full` for compatibility with previous installs. For a fresh clone in `~/nexa-one-radxa`, run the following from that directory after the foreground test. These commands refuse to replace existing files. If either file already exists, review it before updating the service. Stop the foreground process first.

```bash
mkdir -p ~/.config/systemd/user ~/.config/nexa-one
(
    set -euC
    umask 077
    test -x "$HOME/nexa-one-radxa/.venv/bin/python3"
    test -n "${NEXA_USB_ID:-}"
    printf 'NEXA_USB_ID=%s\n' "$NEXA_USB_ID" > ~/.config/nexa-one/serial.env
    sed 's|%h/nexa-one-full|%h/nexa-one-radxa|g' nexa.service > ~/.config/systemd/user/nexa.service
    systemctl --user daemon-reload
    systemctl --user enable --now nexa.service
)
journalctl --user -u nexa.service -n 30 --no-pager
```

Use `systemctl --user stop nexa.service` before backup or maintenance. Start it again after serial tools exit. A user unit requires a running user manager.

## Protocol and trust

- Only attach a trusted device. The service binds no public management socket. USB device matching identifies a port and is not cryptographic authentication.
- `hello` negotiates v1, reports methods and resets subscriptions. `system.status` returns CPU, RAM, temperature, root disk utilization, interface, IP and uptime. The firmware polls once per second. `ping` and `subscribe` are available to other clients. The serial reader retries every second after device loss.
- The wire protocol rejects all `term.*` methods. A handshake no longer starts a shell or loads a speech model. The historical local PTY worker is outside the protocol.
- Restart and shutdown require a separate local terminal confirmation within 20 seconds. The systemd service cannot approve those actions.
- Existing optional features include network management, tasks, files, Codex and voice. These carry additional permissions and may require external services. Use them only on your own trusted setup. The optional voice dependencies are listed in `requirements.txt`. A model must be cached for offline transcription.

## Test without a display

The paired test in [the firmware repo](https://github.com/hphun9/nexa-one-firmware/blob/develop/tests/test_link.py) compiles a small C client, runs this daemon and replaces its pseudo-terminal between two sessions. It uses real local status samples and leaves the physical USB device alone.

```bash
.venv/bin/python ../nexa-one-firmware/tests/test_link.py "$PWD"
```

For a one-shot manual exchange, pipe v1 requests to `python3 -m radxa_daemon --stdio`. The serial transport handles periodic events. Standard I/O emits replies and queued events when a request arrives.
# NEXA ONE Radxa companion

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

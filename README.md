# NEXA ONE Radxa Companion Daemon (`v0.7.0`)

Linux companion service for **Radxa Zero 3W** driving NEXA ONE Full Mode over USB CDC (`/dev/ttyACM0`).

Firmware & UI repository: **https://github.com/hphun9/nexa-one-firmware**

## Features
- **NDJSON Wire Protocol v1** (`radxa_daemon/protocol.py`) over USB CDC (`radxa_daemon/transport.py`)
- **Offline Speech-to-Text (`radxa_daemon/voice_stt.py`)**: receives 16 kHz PCM16 chunks streamed from ESP32-S3 ES8311 mic, runs `faster-whisper` (`int8` + `vad_filter`) for Vietnamese (`vi`) and English (`en`), and feeds Codex AI
- **Codex CLI Integration (`radxa_daemon/workers.py`)**: streaming status progress (`ai.progress`), `ai.cancel` process-group interrupt, Read-Only (`-s read-only`) and Agent (`-s workspace-write`) toggle, and multi-turn session history (`codex exec resume`)
- **Persistent Interactive Bash PTY**: real `pty.openpty()` shell with `Ctrl+C`, CWD tracking, and clean screen buffer
- **Radxa Wi-Fi & Bluetooth Control (`radxa_daemon/system_ops.py`)**: non-blocking `nmcli` Wi-Fi scan/connect/disconnect/radio toggle and `bluetoothctl` scan/pair/connect/disconnect/remove
- **Tasks, Services, Projects & File Browser** (`system_ops.py`)

## Setup on Radxa Zero 3W
```bash
mkdir -p ~/nexa-one-full ~/.config/systemd/user ~/.config/nexa-one
# Clone into ~/nexa-one-full
python3 -m venv --system-site-packages ~/nexa-one-full/.venv
~/nexa-one-full/.venv/bin/pip install -r requirements.txt

# Configure USB MAC/serial in ~/.config/nexa-one/serial.env
# NEXA_USB_ID=cc:68:c7:8d:13:20

cp nexa.service ~/.config/systemd/user/nexa.service
systemctl --user daemon-reload
systemctl --user enable --now nexa.service

# Run unit tests
~/nexa-one-full/.venv/bin/python3 -m unittest radxa_daemon.test_daemon -v
```

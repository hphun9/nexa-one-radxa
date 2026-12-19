#!/bin/sh
set -eu
umask 077
: "${NEXA_USB_SERIAL:?Pair the panel in the user environment file}"
: "${XDG_RUNTIME_DIR:?Start as a systemd user service}"
if [ -n "${NEXA_DISPLAY:-}" ]; then
    export DISPLAY="$NEXA_DISPLAY"
    exec /usr/bin/python3 -B nexa_mirror.py
fi
if [ "${1:-}" != inner ]; then
    export XAUTHORITY="$XDG_RUNTIME_DIR/nexa-view/Xauthority"
    : > "$XAUTHORITY"
    exec /usr/bin/xvfb-run -n 91 -f "$XAUTHORITY" -s "-screen 0 480x320x24 -nolisten tcp -noreset" /bin/sh "$0" inner
fi
xset s off
xsetroot -solid '#081622'
export GDK_BACKEND=x11 WEBKIT_DISABLE_COMPOSITING_MODE=1
# Terminal children do not need the USB pairing value. Fail together on exit:
# systemd tears down this service cgroup and starts a clean private X server.
exec /bin/bash -ec '
    openbox --sm-disable &
    env -u NEXA_USB_SERIAL /usr/bin/python3 -B pocket.py &
    /usr/bin/python3 -B nexa_mirror.py --pocket &
    wait -n || :
    exit 1
'

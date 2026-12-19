#!/bin/sh
set -eu
umask 077
: "${NEXA_USB_SERIAL:?Pair the panel in the user environment file}"
: "${XDG_RUNTIME_DIR:?Start as a systemd user service}"
if [ "${1:-}" = monitor ]; then
    while :; do
        clear
        printf 'RADXA ZERO 3W     |     NEXA ONE     |     USB\n\n'
        date
        uptime -p
        printf '\nMEMORY\n'
        free -h | awk 'NR==2 {print "Used: "$3" / "$2"    Available: "$7}'
        printf '\nSTORAGE\n'
        df -h / | awk 'NR==2 {print "Used: "$3" / "$2"    Free: "$4}'
        sleep 2
    done
fi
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
openbox --sm-disable &
xterm -T 'Radxa Zero 3W | USB' -fa 'DejaVu Sans Mono' -fs 9 -bg '#081622' -fg '#8fe3dc' \
    -geometry 57x18+7+12 -e /bin/sh "$0" monitor &
exec /usr/bin/python3 -B nexa_mirror.py

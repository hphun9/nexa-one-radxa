"""Linux USB CDC serial transport with immediate async event flushing."""
import fcntl
import json
import os
import select
import sys
import termios
import time
import tty
from contextlib import contextmanager
from .power import PowerApproval
from .protocol import Session


@contextmanager
def serial_fd(path):
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved = termios.tcgetattr(fd)
        try:
            tty.setraw(fd, termios.TCSANOW)
            config = termios.tcgetattr(fd)
            config[2] = (config[2] | termios.CLOCAL | termios.CREAD) & ~termios.CRTSCTS
            config[4] = config[5] = termios.B115200
            termios.tcsetattr(fd, termios.TCSANOW, config)
            termios.tcflush(fd, termios.TCIFLUSH)
            yield fd
        finally:
            try:
                termios.tcsetattr(fd, termios.TCSANOW, saved)
            except termios.error:
                pass
    finally:
        os.close(fd)


def send(fd, packet):
    pending = memoryview(packet)
    deadline = time.monotonic() + 0.6
    while pending:
        delay = deadline - time.monotonic()
        if delay <= 0 or not select.select([], [fd], [], delay)[1]:
            raise TimeoutError("USB write timeout")
        n = os.write(fd, pending)
        if not n:
            raise OSError("USB write lost")
        pending = pending[n:]


def log(event, **details):
    print(json.dumps(dict(event=event, **details)), file=sys.stderr, flush=True)


def pump(fd, *, allow_probe=False):
    power = PowerApproval() if allow_probe and sys.stdin.isatty() and sys.stderr.isatty() else None
    session = Session(allow_probe=allow_probe, power=power)
    last_sample = None
    received = lines = skipped = 0
    hint = time.monotonic() + 6
    deadline = time.monotonic() + 1

    while True:
        # Flush any asynchronous worker events immediately before waiting on select().
        for ev_pkt in session.pop_events():
            send(fd, ev_pkt)

        now = time.monotonic()
        timers = [now + 0.05]  # 50 ms max wake to deliver async AI/terminal events promptly
        if session.subscribed:
            timers.append(deadline)
        if hint is not None:
            timers.append(hint)
        if last_sample is not None:
            timers.append(last_sample + 3.5)

        readers = [fd]
        if power and power.expected:
            timers.append(power.deadline)
            readers.append(sys.stdin)

        delay = max(0.0, min(timers) - now)
        ready = select.select(readers, [], [], delay)[0]

        if fd in ready:
            data = os.read(fd, 1024)
            if not data:
                raise OSError("USB disconnected")
            received += len(data)
            lines += data.count(b"\n")
            for reply in session.feed(data):
                msg = json.loads(reply)
                if allow_probe and msg.get("id") is None:
                    skipped += 1
                    if skipped == 1:
                        log("non_protocol_input", reason=msg.get("error"), rx_bytes=received)
                    continue
                send(fd, reply)
                if "error" in msg:
                    log("request_rejected", reason=msg["error"])
                result = msg.get("result", {})
                if "selected" in result:
                    log("hello", version=result["selected"], full=True)
                elif "ai_accepted" in result:
                    log("ai_cmd", stage=result.get("stage", ""))
                elif "ai_cancelled" in result:
                    log("ai_cancel", cancelled=result["ai_cancelled"])
                elif any(k in result for k in ("term_accepted", "interrupted", "term_out")):
                    log("term_cmd", keys=sorted(result.keys()))
                elif "wifi_accepted" in result or "bt_accepted" in result:
                    log("net_cmd", **{k: v for k, v in result.items() if k in ("wifi_status", "bt_status")})
                if "cpu" in result:
                    if not session.ready:
                        log("standard_probe_answered", **result)
                    else:
                        if last_sample is None:
                            log("telemetry_started", **result)
                        last_sample = time.monotonic()
                    hint = None

        for ev_pkt in session.pop_events():
            send(fd, ev_pkt)

        now = time.monotonic()
        if hint is not None and now >= hint:
            log("waiting_for_lcd", rx_bytes=received, lines=lines, ignored=skipped)
            hint = None
        if last_sample is not None and now - last_sample >= 3.5:
            if power:
                power.cancel()
            log("telemetry_paused")
            last_sample = None
        if power and power.expected:
            if now >= power.deadline or last_sample is None:
                power.cancel()
                log("power_request_expired")
            elif sys.stdin in ready:
                approved = power.confirm(sys.stdin.readline().rstrip("\n"))
                log("power_submitted" if approved else "power_cancelled_or_denied")
        if now >= deadline:
            if event := session.event():
                send(fd, event)
            deadline = now + 1


def serve(resolve, *, allow_probe=False):
    retry = 0
    while True:
        try:
            path = resolve()
            with serial_fd(path) as fd:
                log("usb_open", port=path)
                retry = 0
                pump(fd, allow_probe=allow_probe)
        except (OSError, termios.error) as exc:
            if retry % 30 == 0:
                log("retry", reason=str(exc))
            retry += 1
            time.sleep(1)

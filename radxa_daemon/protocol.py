"""NEXA wire protocol v1 session handler with Full Mode extensions."""
import json
import queue
import threading
from . import system_ops
from .voice_stt import VoiceBuffer, VoiceTranscriber
from .workers import CodexWorker, TerminalWorker

LIMIT = 4096
METHODS = (
    "hello",
    "ping",
    "system.status",
    "system.power.request",
    "subscribe",
    "unsubscribe",
    "ai.ask",
    "ai.cancel",
    "ai.voice.begin",
    "ai.voice.chunk",
    "ai.voice.end",
    "term.exec",
    "term.input",
    "term.interrupt",
    "term.clear",
    "term.sync",
    "net.wifi.scan",
    "net.wifi.connect",
    "net.wifi.disconnect",
    "net.wifi.power",
    "net.bt.status",
    "net.bt.scan",
    "net.bt.action",
    "tasks.info",
    "tasks.action",
    "files.list",
    "files.read",
)


def encode(message):
    return json.dumps(dict(version=1, **message), separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"


class Session:
    def __init__(
        self,
        sample=system_ops.sample_status,
        *,
        allow_probe=False,
        power=None,
        codex=None,
        terminal=None,
        transcriber=None,
    ):
        self.power = power
        self.methods = METHODS
        self.allow_probe = allow_probe
        self.sample = sample
        self.codex = codex if codex is not None else CodexWorker()
        self.terminal = terminal if terminal is not None else TerminalWorker()
        self.transcriber = transcriber if transcriber is not None else VoiceTranscriber()
        self.voice_buf = VoiceBuffer()
        self.terminal.attach_callback(lambda payload: self._emit_event("term.out", payload))
        if transcriber is None:
            threading.Thread(target=self.transcriber.warmup, daemon=True).start()
        self.ready = False
        self.subscribed = False
        self.dropping = False
        self.buf = bytearray()
        self.events = queue.Queue()
        self._net_lock = threading.Lock()
        self._wifi_busy = False
        self._bt_busy = False

    def _run_wifi_job(self, status_msg, fn):
        with self._net_lock:
            if self._wifi_busy:
                return False
            self._wifi_busy = True

        def worker():
            try:
                payload = fn()
            except Exception as exc:
                payload = system_ops.wifi_scan_snapshot(rescan=False, status_msg=f"Wi-Fi err: {str(exc)[:40]}")
            finally:
                with self._net_lock:
                    self._wifi_busy = False
            self._emit_event("net.wifi", payload)

        threading.Thread(target=worker, daemon=True).start()
        return {"wifi_accepted": True, "wifi_status": status_msg}

    def _run_bt_job(self, status_msg, fn):
        with self._net_lock:
            if self._bt_busy:
                return False
            self._bt_busy = True

        def worker():
            try:
                payload = fn()
            except Exception as exc:
                payload = system_ops.bt_snapshot(status_msg=f"BT err: {str(exc)[:40]}")
            finally:
                with self._net_lock:
                    self._bt_busy = False
            self._emit_event("net.bt", payload)

        threading.Thread(target=worker, daemon=True).start()
        return {"bt_accepted": True, "bt_status": status_msg}

    def _emit_event(self, name, data):
        self.events.put(encode({"type": "event", "event": name, "data": data}))

    def pop_events(self):
        out = []
        while True:
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                break
        return out

    def feed(self, data):
        for b in data:
            if b == 10:
                line = bytes(self.buf)
                self.buf.clear()
                if self.dropping:
                    yield encode({"type": "response", "id": None, "error": "too_large"})
                elif line:
                    yield encode(self.handle(line))
                self.dropping = False
            elif len(self.buf) >= LIMIT:
                self.dropping = True
            elif not self.dropping:
                self.buf.append(b)

    def handle(self, line):
        reply = {"type": "response", "id": None}
        try:
            obj = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            return dict(reply, error="invalid_json")
        if not isinstance(obj, dict):
            return dict(reply, error="bad_request")
        ident = obj.get("id")
        if not isinstance(ident, str) or not 1 <= len(ident) <= 32 or not ident.isascii() or not ident.isalnum():
            return dict(reply, error="bad_id")
        reply["id"] = ident
        method, params = obj.get("method"), obj.get("params")
        if obj.get("type") != "request" or not isinstance(params, dict):
            return dict(reply, error="bad_request")
        if type(obj.get("version")) is not int or obj["version"] != 1:
            return dict(reply, error="version")

        if method == "hello":
            if self.power:
                self.power.cancel()
            self.ready = self.subscribed = False
            versions = params.get("versions")
            if not isinstance(versions, list) or not any(type(v) is int and v == 1 for v in versions):
                return dict(reply, error="version")
            if params.get("device") != "nexa-ui":
                return dict(reply, error="device")
            self.ready = True
            self.terminal.ensure_started()
            self._emit_event("term.out", self.terminal.snapshot())
            result = {"device": "nexa-linux", "selected": 1, "methods": self.methods}
        elif (
            self.allow_probe
            and not self.ready
            and method == "system.status"
            and not params
            and ident.isdecimal()
            and 3 <= len(ident) <= 10
        ):
            s = self.sample()
            result = dict(
                s,
                cpu_usage=s["cpu"],
                ram_usage=s["ram"],
                temperature=s["temp"],
                storage_usage=s["disk"],
                ai_busy=self.codex.is_busy(),
                term_busy=self.terminal.is_busy(),
                cwd=self.terminal.cwd,
            )
        elif not self.ready:
            return dict(reply, error="hello_required")
        elif method not in self.methods:
            return dict(reply, error="unknown_method")
        elif method == "system.power.request":
            if params not in ({"action": "restart"}, {"action": "shutdown"}):
                return dict(reply, error="bad_params")
            if not self.power:
                result = {"approval": "local_tty_required"}
            else:
                if not self.power.request(params["action"]):
                    return dict(reply, error="pending")
                result = {"approval": "local"}
        elif method in ("subscribe", "unsubscribe"):
            if params != {"event": "system.status"}:
                return dict(reply, error="bad_params")
            self.subscribed = method == "subscribe"
            result = {"subscribed": self.subscribed}
        elif method == "ping":
            if params:
                return dict(reply, error="bad_params")
            result = {"pong": True}
        elif method == "system.status":
            if params:
                return dict(reply, error="bad_params")
            result = dict(
                self.sample(),
                ai_busy=self.codex.is_busy(),
                term_busy=self.terminal.is_busy(),
                cwd=self.terminal.cwd,
            )
        elif method == "ai.ask":
            prompt = params.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                return dict(reply, error="bad_params")
            new_chat = bool(params.get("new", False))
            mode = "rw" if params.get("mode") == "rw" else "ro"
            started = self.codex.ask(
                prompt.strip(),
                new_chat,
                lambda payload: self._emit_event("ai.reply", payload),
                mode=mode,
                on_progress=lambda stage: self._emit_event("ai.progress", {"stage": stage}),
            )
            if not started:
                return dict(reply, error="ai_busy")
            result = {"ai_accepted": True, "stage": f"Codex ({'Agent' if mode == 'rw' else 'RO'})..."}
        elif method == "ai.cancel":
            cancelled = self.codex.cancel()
            result = {"ai_cancelled": cancelled}
        elif method == "ai.voice.begin":
            if self.codex.is_busy():
                return dict(reply, error="ai_busy")
            self.voice_buf.begin(
                rate=params.get("rate", 16000),
                expected_bytes=params.get("bytes", 0),
                lang=params.get("lang", "vi"),
                mode=params.get("mode", "ro"),
            )
            result = {"voice_begin": True}
        elif method == "ai.voice.chunk":
            ok, info = self.voice_buf.add_chunk(params.get("seq"), params.get("data"))
            if not ok:
                return dict(reply, error=str(info))
            result = {"voice_rx": info}
        elif method == "ai.voice.end":
            pcm, rate, lang, mode = self.voice_buf.finish()
            if pcm is None:
                return dict(reply, error="voice_not_started")

            def voice_job():
                self._emit_event("ai.progress", {"stage": f"STT ({lang.upper()})..."})
                text, err = self.transcriber.transcribe_pcm16(pcm, sample_rate=rate, lang=lang)
                if err or not text:
                    self._emit_event(
                        "ai.reply",
                        {
                            "prompt": "(Voice)",
                            "ai_text": "",
                            "ai_err": err or "Speech recognition failed",
                            "ok": False,
                        },
                    )
                    return
                self._emit_event("ai.progress", {"stage": f"Heard: {text[:36]}", "prompt": text[:180]})
                started = self.codex.ask(
                    text,
                    False,
                    lambda payload: self._emit_event("ai.reply", payload),
                    mode=mode,
                    on_progress=lambda stage: self._emit_event("ai.progress", {"stage": stage}),
                )
                if not started:
                    self._emit_event(
                        "ai.reply",
                        {
                            "prompt": text[:180],
                            "ai_text": "",
                            "ai_err": "ai_busy",
                            "ok": False,
                        },
                    )

            threading.Thread(target=voice_job, daemon=True).start()
            result = {"ai_accepted": True, "stage": f"STT ({lang.upper()})..."}
        elif method == "term.exec":
            cmd = params.get("cmd")
            if not isinstance(cmd, str) or not cmd.strip():
                return dict(reply, error="bad_params")
            started = self.terminal.run(cmd.strip())
            if not started:
                return dict(reply, error="term_err")
            result = {"term_accepted": True}
        elif method == "term.input":
            data = params.get("data")
            if not isinstance(data, str) or not data:
                return dict(reply, error="bad_params")
            ok = self.terminal.send_input(data)
            result = {"term_accepted": ok}
        elif method == "term.interrupt":
            result = {"interrupted": self.terminal.interrupt()}
        elif method == "term.clear":
            result = self.terminal.clear()
        elif method == "term.sync":
            self.terminal.ensure_started()
            result = self.terminal.snapshot()
        elif method == "net.wifi.scan":
            res = self._run_wifi_job("Scanning Radxa Wi-Fi...", lambda: system_ops.wifi_scan_snapshot(rescan=True))
            if not res:
                return dict(reply, error="wifi_busy")
            result = res
        elif method == "net.wifi.connect":
            ssid = params.get("ssid", "")
            pwd = params.get("password", "")
            if not isinstance(ssid, str) or not ssid.strip() or not isinstance(pwd, str):
                return dict(reply, error="bad_params")
            res = self._run_wifi_job(
                f"Connecting {ssid.strip()[:20]}...",
                lambda s=ssid.strip(), p=pwd: system_ops.wifi_connect(s, p),
            )
            if not res:
                return dict(reply, error="wifi_busy")
            result = res
        elif method == "net.wifi.disconnect":
            res = self._run_wifi_job("Disconnecting Wi-Fi...", system_ops.wifi_disconnect)
            if not res:
                return dict(reply, error="wifi_busy")
            result = res
        elif method == "net.wifi.power":
            on = bool(params.get("on", True))
            res = self._run_wifi_job(
                "Wi-Fi power ON..." if on else "Wi-Fi power OFF...",
                lambda flag=on: system_ops.wifi_power(flag),
            )
            if not res:
                return dict(reply, error="wifi_busy")
            result = res
        elif method == "net.bt.status":
            res = self._run_bt_job("Reading Radxa BT...", system_ops.bt_snapshot)
            if not res:
                return dict(reply, error="bt_busy")
            result = res
        elif method == "net.bt.scan":
            res = self._run_bt_job("Scanning Radxa BT (5s)...", lambda: system_ops.bt_scan(5))
            if not res:
                return dict(reply, error="bt_busy")
            result = res
        elif method == "net.bt.action":
            action = params.get("action", "")
            mac = params.get("mac", "")
            if not isinstance(action, str) or not action.strip() or not isinstance(mac, str):
                return dict(reply, error="bad_params")
            res = self._run_bt_job(
                f"BT {action.strip()}...",
                lambda a=action.strip(), m=mac.strip(): system_ops.bt_action(a, m),
            )
            if not res:
                return dict(reply, error="bt_busy")
            result = res
        elif method == "tasks.info":
            view = params.get("view", "overview")
            if not isinstance(view, str):
                return dict(reply, error="bad_params")
            result = system_ops.tasks_info(view)
        elif method == "tasks.action":
            action = params.get("action")
            target = params.get("target", "")
            if not isinstance(action, str) or not isinstance(target, str):
                return dict(reply, error="bad_params")
            result = system_ops.tasks_action(action, target)
        elif method == "files.list":
            path = params.get("path", "")
            if not isinstance(path, str):
                return dict(reply, error="bad_params")
            result = system_ops.files_list(path)
        elif method == "files.read":
            path = params.get("path")
            if not isinstance(path, str) or not path:
                return dict(reply, error="bad_params")
            result = system_ops.files_read(path)
        else:
            return dict(reply, error="unknown_method")
        return dict(reply, result=result)

    def event(self):
        if self.subscribed:
            data = dict(
                self.sample(),
                ai_busy=self.codex.is_busy(),
                term_busy=self.terminal.is_busy(),
                cwd=self.terminal.cwd,
            )
            return encode({"type": "event", "event": "system.status", "data": data})
        return None

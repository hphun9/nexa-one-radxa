"""Background workers for Codex CLI (read-only) and persistent interactive bash PTY Terminal."""
import codecs
import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import tempfile
import termios
import threading
import time
from pathlib import Path


ANSI_RE = re.compile(
    r"\x1b\[[0-9;?<>!]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[PX^_][^\x1b]*\x1b\\"
    r"|\x1b[()#][0-9A-Za-z]"
    r"|\x1b[=>78cDEHMNOZ]"
)
OSC7_RE = re.compile(r"\x1b\]7;([^\x07\x1b]+)(?:\x07|\x1b\\)")
SESSION_RE = re.compile(r"session id:\s*([0-9a-fA-F-]{8,64})")


def strip_ansi(text):
    return ANSI_RE.sub("", (text or "").replace("\r\n", "\n")).replace("\r", "")


def find_codex_bin():
    local = Path.home() / ".local/bin/codex"
    if local.exists():
        return str(local)
    return shutil.which("codex") or ""


class CodexWorker:
    def __init__(self, codex_bin=None, timeout_s=90):
        self._lock = threading.Lock()
        self._busy = False
        self._cancelled = False
        self._proc = None
        self._codex_bin = codex_bin
        self._timeout_s = timeout_s
        self.last_session_id = None
        self.history = []

    def is_busy(self):
        with self._lock:
            return self._busy

    def reset_history(self):
        with self._lock:
            self.last_session_id = None
            self.history.clear()

    def _format_history_locked(self):
        if not self.history:
            return ""
        chunks = []
        for role, msg in self.history[-6:]:
            tag = "You" if role == "user" else "Codex"
            chunks.append(f"{tag}: {msg}")
        txt = "\n\n".join(chunks)
        if len(txt) > 1380:
            txt = "...\n" + txt[-1370:]
        return txt

    def _build_cmd(self, bin_path, out_path, prompt, session_id=None, mode="ro"):
        wrapped = (
            "Answer concisely in plain ASCII/UTF-8 text (max 450 chars, no markdown tables) "
            "for a 3.5-inch LCD. User: " + prompt
        )
        sandbox_mode = "workspace-write" if mode == "rw" else "read-only"
        if session_id:
            return [
                bin_path,
                "exec",
                "resume",
                session_id,
                "--skip-git-repo-check",
                "-c",
                'approval_policy="never"',
                "-c",
                'model_reasoning_effort="low"',
                "-o",
                out_path,
                wrapped,
            ]
        return [
            bin_path,
            "exec",
            "-s",
            sandbox_mode,
            "--skip-git-repo-check",
            "-c",
            'approval_policy="never"',
            "-c",
            'model_reasoning_effort="low"',
            "-o",
            out_path,
            wrapped,
        ]

    def _run_once(self, cmd, out_path, on_progress=None):
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=str(Path.home()),
            start_new_session=True,
        )
        with self._lock:
            self._proc = proc

        logs = []
        timed_out = False
        deadline = time.monotonic() + float(self._timeout_s)
        last_prog = 0.0

        try:
            while True:
                if time.monotonic() > deadline:
                    timed_out = True
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        pass
                    break
                if proc.stdout is None:
                    break
                ready, _, _ = select.select([proc.stdout], [], [], 0.25)
                if ready:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    logs.append(line)
                    now = time.monotonic()
                    if on_progress and (now - last_prog >= 1.2):
                        clean_ln = strip_ansi(line).strip()
                        if clean_ln and not clean_ln.startswith("{"):
                            on_progress(clean_ln[:56])
                            last_prog = now
                elif proc.poll() is not None:
                    rem = proc.stdout.read()
                    if rem:
                        logs.append(rem)
                    break
            rc = proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            rc = -9
        finally:
            with self._lock:
                self._proc = None

        reply = ""
        if os.path.exists(out_path):
            with open(out_path, "r", encoding="utf-8", errors="replace") as f:
                reply = f.read().strip()
        return rc, "".join(logs), reply, timed_out

    def cancel(self):
        with self._lock:
            proc = self._proc
            if not self._busy or proc is None:
                return False
            self._cancelled = True
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass
        return True

    def ask(self, prompt, new_chat, on_complete, mode="ro", on_progress=None):
        with self._lock:
            if self._busy:
                return False
            self._busy = True
            self._cancelled = False
            if new_chat:
                self.last_session_id = None
                self.history.clear()

        def worker():
            reply_text = ""
            err_text = ""
            ok = False
            try:
                bin_path = self._codex_bin or find_codex_bin()
                if not bin_path:
                    err_text = "codex binary not found"
                else:
                    if on_progress:
                        tag = "Agent" if mode == "rw" else "RO"
                        on_progress(f"Codex ({tag}) thinking...")
                    fd, out_path = tempfile.mkstemp(prefix="nexa_codex_", suffix=".txt")
                    os.close(fd)
                    try:
                        sess = None if new_chat else self.last_session_id
                        cmd = self._build_cmd(bin_path, out_path, prompt, session_id=sess, mode=mode)
                        rc, logs, reply, timed_out = self._run_once(cmd, out_path, on_progress=on_progress)
                        with self._lock:
                            was_cancelled = self._cancelled
                        if not was_cancelled and not timed_out and (rc != 0 or not reply) and sess is not None:
                            self.last_session_id = None
                            cmd = self._build_cmd(bin_path, out_path, prompt, session_id=None, mode=mode)
                            rc, logs, reply, timed_out = self._run_once(cmd, out_path, on_progress=on_progress)
                            with self._lock:
                                was_cancelled = self._cancelled

                        m = SESSION_RE.search(logs)
                        if m and not new_chat and not was_cancelled:
                            self.last_session_id = m.group(1)

                        if was_cancelled:
                            err_text = "Cancelled by user"
                            with self._lock:
                                reply_text = self._format_history_locked()
                        elif timed_out:
                            err_text = f"codex timed out ({self._timeout_s}s)"
                        elif rc == 0 and reply:
                            clean_rep = strip_ansi(reply).strip()
                            if len(clean_rep) > 650:
                                clean_rep = clean_rep[:646] + "..."
                            with self._lock:
                                self.history.append(("user", prompt.strip()[:120]))
                                self.history.append(("assistant", clean_rep))
                                if len(self.history) > 12:
                                    self.history = self.history[-12:]
                                reply_text = self._format_history_locked()
                            ok = True
                        else:
                            tail = strip_ansi(logs).strip().splitlines()[-1:] or ["codex failed"]
                            err_text = f"codex rc={rc}: {tail[0][:70]}"
                    finally:
                        try:
                            os.unlink(out_path)
                        except OSError:
                            pass
            except Exception as exc:
                err_text = f"codex err: {str(exc)[:75]}"
            finally:
                with self._lock:
                    self._busy = False
                    self._proc = None
                on_complete(
                    {
                        "prompt": prompt[:180],
                        "ai_text": reply_text,
                        "ai_err": err_text,
                        "ok": ok,
                    }
                )

        threading.Thread(target=worker, daemon=True).start()
        return True


class PtyScreenBuffer:
    """Minimal stateful line-oriented terminal screen buffer for a 3.5-inch LCD."""

    def __init__(self, max_lines=24, max_chars=1200):
        self.max_lines = max_lines
        self.max_chars = max_chars
        self.lines = [""]
        self.col = 0
        self._esc_buf = ""

    def clear(self):
        self.lines = [""]
        self.col = 0
        self._esc_buf = ""

    def feed(self, text):
        if not text:
            return
        combined = self._esc_buf + text
        self._esc_buf = ""

        # Hold back incomplete trailing ESC/CSI/OSC sequence so partial reads stay clean.
        esc_idx = combined.rfind("\x1b")
        if esc_idx != -1:
            tail = combined[esc_idx:]
            if len(tail) < 96 and not ANSI_RE.search(tail):
                self._esc_buf = tail
                combined = combined[:esc_idx]

        # Handle clear-screen CSI sequences before stripping ANSI.
        clear_idx = max(combined.rfind("\x1b[2J"), combined.rfind("\x1b[3J"))
        if clear_idx != -1:
            self.lines = [""]
            self.col = 0
            combined = combined[clear_idx + 4 :]

        clean = ANSI_RE.sub("", combined)
        for ch in clean:
            if ch == "\n":
                self.lines.append("")
                if len(self.lines) > self.max_lines:
                    self.lines = self.lines[-self.max_lines :]
                self.col = 0
            elif ch == "\r":
                self.col = 0
            elif ch in ("\b", "\x7f"):
                if self.col > 0:
                    self.col -= 1
            elif ch == "\x07":
                continue
            elif ch == "\t" or ord(ch) >= 0x20:
                c = "  " if ch == "\t" else ch
                for sub in c:
                    cur = self.lines[-1]
                    if self.col < len(cur):
                        self.lines[-1] = cur[: self.col] + sub + cur[self.col + 1 :]
                    else:
                        if self.col > len(cur):
                            cur = cur + (" " * (self.col - len(cur)))
                        self.lines[-1] = cur + sub
                    self.col += 1
                    if len(self.lines[-1]) > 240:
                        self.lines[-1] = self.lines[-1][:240]

    def render(self):
        txt = "\n".join(self.lines)
        if len(txt) > self.max_chars:
            txt = "...\n" + txt[-(self.max_chars - 5) :]
        return txt


class TerminalWorker:
    """Real persistent interactive bash PTY session on Radxa."""

    def __init__(self, initial_cwd=None, timeout_s=15):
        self._lock = threading.Lock()
        self._timeout_s = timeout_s
        self.cwd = initial_cwd or str(Path.home())
        self._master_fd = None
        self._proc = None
        self._closed = False
        self._callbacks = []
        self._buf = PtyScreenBuffer()
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._last_rx = 0.0
        self._pending_emit = False
        self._thread = None

    def attach_callback(self, cb):
        with self._lock:
            if cb not in self._callbacks:
                self._callbacks.append(cb)
        self.ensure_started()

    def _notify(self):
        with self._lock:
            cbs = list(self._callbacks)
            payload = {
                "cmd": "",
                "cwd": self.cwd[:120],
                "rc": 0,
                "busy": self._is_fg_busy_locked(),
                "term_out": self._buf.render(),
            }
        for cb in cbs:
            try:
                cb(payload)
            except Exception:
                pass

    def _is_fg_busy_locked(self):
        if self._proc is None or self._master_fd is None:
            return False
        if self._proc.poll() is not None:
            return False
        try:
            fg = os.tcgetpgrp(self._master_fd)
            return fg != self._proc.pid
        except OSError:
            return False

    def is_busy(self):
        with self._lock:
            return self._is_fg_busy_locked()

    def snapshot(self):
        with self._lock:
            return {
                "cmd": "",
                "cwd": self.cwd[:120],
                "rc": 0,
                "busy": self._is_fg_busy_locked(),
                "term_out": self._buf.render(),
            }

    def ensure_started(self):
        with self._lock:
            if self._closed:
                return
            if self._proc is not None and self._proc.poll() is None and self._master_fd is not None:
                return
            self._spawn_locked()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._reader_loop, daemon=True)
                self._thread.start()

    def _spawn_locked(self):
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None

        master_fd, slave_fd = pty.openpty()
        try:
            winsz = struct.pack("HHHH", 18, 56, 0, 0)
            fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsz)
        except OSError:
            pass

        env = os.environ.copy()
        extra_path = f"{Path.home() / '.local/bin'}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        cur_path = env.get("PATH", "")
        env["PATH"] = f"{extra_path}:{cur_path}" if cur_path else extra_path
        env["TERM"] = "dumb"
        env["NO_COLOR"] = "1"
        env["PAGER"] = "cat"
        env["GIT_PAGER"] = "cat"
        env["HISTCONTROL"] = "ignoreboth"
        env["PS1"] = r"\w\$ "
        env["PROMPT_COMMAND"] = 'printf "\\033]7;%s\\007" "$PWD"'

        start_dir = self.cwd if os.path.isdir(self.cwd) else str(Path.home())

        def _child_setup():
            os.setsid()
            try:
                fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        bash_bin = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
        proc = subprocess.Popen(
            [bash_bin, "--noprofile", "--norc", "-i"],
            cwd=start_dir,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            preexec_fn=_child_setup,
            close_fds=True,
        )
        os.close(slave_fd)
        os.set_blocking(master_fd, False)
        self._master_fd = master_fd
        self._proc = proc
        self._decoder.reset()

    def _update_cwd_from_proc(self, raw_text):
        for m in OSC7_RE.finditer(raw_text):
            cand = m.group(1).strip()
            if cand and os.path.isdir(cand):
                self.cwd = cand
        if self._proc is not None:
            proc_cwd = f"/proc/{self._proc.pid}/cwd"
            if os.path.exists(proc_cwd):
                try:
                    real = os.readlink(proc_cwd)
                    if real:
                        self.cwd = real
                except OSError:
                    pass

    def _reader_loop(self):
        last_emit = 0.0
        while True:
            with self._lock:
                if self._closed:
                    return
                fd = self._master_fd
                proc = self._proc

            if fd is None or proc is None:
                time.sleep(0.05)
                continue

            if proc.poll() is not None:
                with self._lock:
                    if not self._closed:
                        self._buf.feed("\n[shell exited; restarting]\n")
                        self._spawn_locked()
                self._notify()
                continue

            try:
                ready, _, _ = select.select([fd], [], [], 0.08)
            except (OSError, ValueError):
                ready = []

            if fd in ready:
                got_bytes = b""
                for _ in range(8):
                    try:
                        chunk = os.read(fd, 4096)
                        if not chunk:
                            break
                        got_bytes += chunk
                    except BlockingIOError:
                        break
                    except OSError:
                        break
                if got_bytes:
                    text = self._decoder.decode(got_bytes, False)
                    with self._lock:
                        self._update_cwd_from_proc(text)
                        self._buf.feed(text)
                        self._pending_emit = True
                        self._last_rx = time.monotonic()

            now = time.monotonic()
            should_emit = False
            with self._lock:
                if self._pending_emit and (now - last_emit >= 0.09 or now - self._last_rx >= 0.06):
                    self._pending_emit = False
                    should_emit = True
            if should_emit:
                last_emit = now
                self._notify()

    def send_input(self, data):
        if not data:
            return False
        self.ensure_started()
        with self._lock:
            fd = self._master_fd
        if fd is None:
            return False
        payload = data.encode("utf-8", errors="replace")
        try:
            view = memoryview(payload)
            while view:
                try:
                    n = os.write(fd, view)
                    if n <= 0:
                        break
                    view = view[n:]
                except BlockingIOError:
                    select.select([], [fd], [], 0.2)
            return True
        except OSError:
            return False

    def run(self, cmd, on_complete=None):
        if on_complete is not None:
            self.attach_callback(on_complete)
        line = cmd if cmd.endswith("\n") else (cmd + "\n")
        return self.send_input(line)

    def interrupt(self):
        return self.send_input("\x03")

    def clear(self):
        self.ensure_started()
        with self._lock:
            self._buf.clear()
        # Send newline so bash reprints its fresh prompt at line 0
        self.send_input("\n")
        return self.snapshot()

    def close(self):
        with self._lock:
            self._closed = True
            proc = self._proc
            fd = self._master_fd
            self._proc = None
            self._master_fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass

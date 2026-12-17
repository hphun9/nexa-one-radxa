"""Safe allowlisted power actions for Radxa Zero 3W."""
import secrets
import subprocess
import sys
import time


class PowerApproval:
    def __init__(self):
        self.cancel()

    def cancel(self):
        self.expected = None
        self.deadline = 0
        self.command = None

    def request(self, action):
        if self.expected or action not in ("restart", "shutdown"):
            return False
        self.command = "reboot" if action == "restart" else "poweroff"
        self.expected = f"{self.command.upper()} {secrets.token_hex(3)}"
        self.deadline = time.monotonic() + 20
        print(
            f"LCD requests {self.command} of THIS Radxa. To approve, type "
            f"{self.expected} within 20 seconds.",
            file=sys.stderr,
            flush=True,
        )
        return True

    def confirm(self, line):
        ok = self.expected and line == self.expected and time.monotonic() < self.deadline
        command = self.command
        self.cancel()
        if not ok:
            return False
        args = ["/usr/bin/systemctl", "--no-ask-password", "--no-block", command]
        try:
            return subprocess.run(args, stdin=subprocess.DEVNULL, timeout=2).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

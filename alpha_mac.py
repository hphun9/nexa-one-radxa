"""macOS: hidden dialog -> SSH stdin -> trusted paired Radxa. No secret arguments."""

import argparse
import re
import resource
import subprocess
import time

SCRIPT = """text returned of (display dialog "Dán khóa OpenAI MỚI cho Alpha. Không dùng lại khóa đã gửi trong chat. Khóa sẽ đi qua SSH và USB đến NEXA. Chỉ bấm Lưu trên mạch nếu đồng ý lưu không mã hóa." default answer "" with hidden answer buttons {"Hủy", "Chuyển"} cancel button "Hủy" default button "Chuyển" with title "NEXA | Alpha" giving up after 80)"""


def prompt():
    result = subprocess.run(
        ["/usr/bin/osascript", "-e", SCRIPT],
        check=False,
        capture_output=True,
        timeout=90,
    )
    if result.returncode:
        return b""
    return result.stdout.removesuffix(b"\n")


def send(ssh, data=None):
    mode = "--stdin" if data is not None else "--status"
    cmd = ssh + [
        "cd ~/nexa-view-driver && exec /usr/bin/python3 -B alpha_link.py " + mode
    ]
    p = subprocess.run(
        cmd, check=False, input=data or b"", capture_output=True, timeout=12
    )
    if p.returncode or p.stdout.strip() not in (
        b"CLOSED",
        b"READY",
        b"STAGED",
        b"SAVED",
    ):
        raise SystemExit("Không kết nối được với dịch vụ Alpha qua SSH.")
    return p.stdout.strip()


def setup(ssh):
    if send(ssh) != b"READY":
        raise SystemExit("Mở Alpha > API > Nhận USB trên NEXA rồi thử lại.")
    data = prompt()
    if not re.fullmatch(rb"sk-[a-zA-Z0-9_-]{29,316}", data):
        raise SystemExit("Đã hủy hoặc định dạng khóa không hợp lệ. Chưa gửi.")
    if send(ssh, data) != b"STAGED":
        raise SystemExit("Không xác nhận được việc nhận khóa. Kiểm tra màn hình NEXA.")
    del data
    print("Đã nhận trên mạch. Chạm Lưu để ghi vào NVS không mã hóa.", flush=True)
    end = time.monotonic() + 90
    while time.monotonic() < end:
        time.sleep(1)
        if send(ssh) == b"SAVED":
            print("NEXA đã xác minh bản lưu. Chưa kiểm tra dịch vụ API.")
            return
    raise SystemExit("Chưa xác nhận Lưu. Không tự gửi lại.")


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "host",
        help="Trusted SSH alias or user@host (working key or ControlMaster required)",
    )
    parser.add_argument("--socket", help="Existing private SSH control socket")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._@-]*", args.host):
        parser.error("Invalid SSH host")
    remote = [
        "/usr/bin/ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=5",
    ]
    if args.socket:
        remote += ["-S", args.socket]
    try:
        setup(remote + [args.host])
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit(
            "Kết nối hoặc hộp thoại đã hết thời gian. Kiểm tra trên NEXA."
        ) from None

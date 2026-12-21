"""USB discovery and exclusive access shared by setup and execution."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

from device.contract import AdapterError, ErrorCode

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".ios-smoke-tools" / "m1"
APP = "com.student.learnwhat"
WDA = os.environ.get("IOS_SMOKE_WDA_BUNDLE_ID", APP + ".wda")


def devicectl(*args, timeout=20):
    try:
        data = subprocess.check_output(
            ["xcrun", "devicectl", *args, "--json-output", "-", "--quiet"],
            stderr=subprocess.PIPE, timeout=timeout)
        return json.loads(data)["result"]
    except subprocess.TimeoutExpired:
        raise AdapterError(ErrorCode.TIMEOUT, "devicectl") from None
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError):
        raise AdapterError(ErrorCode.OFFLINE, "devicectl: 检查 Xcode、USB、开发者模式和设备信任") from None


def discover(kind):
    if sys.version_info[:2] != (3, 12) or sys.platform != "darwin":
        raise AdapterError(ErrorCode.MISSING, "macOS + Python 3.12")
    matches = []
    for item in devicectl("list", "devices")["devices"]:
        hw, link = item.get("hardwareProperties", {}), item.get("connectionProperties", {})
        if (hw.get("deviceType") == kind and link.get("transportType") == "wired"
                and link.get("pairingState") == "paired" and hw.get("udid")):
            matches.append(hw["udid"])
    if len(matches) != 1:
        raise AdapterError(ErrorCode.TARGET, f"需要一台已信任的 USB {kind}，发现 {len(matches)} 台")
    return matches[0]


def installed(udid):
    apps = devicectl("device", "info", "apps", "--device", udid, timeout=30)["apps"]
    return {a["bundleIdentifier"]: str(a.get("bundleVersion", "")) for a in apps
            if a.get("bundleIdentifier")}


class DeviceLease:
    def __init__(self, udid):
        self.key = hashlib.sha256(udid.encode()).hexdigest()
        self.file = None

    def __enter__(self):
        folder = Path.home() / "Library" / "Caches" / "learnwhat-device-locks"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = (folder / self.key).open("a")
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for port in (8100, 14723):
                with socket.socket() as sock:
                    sock.settimeout(0.3)
                    if sock.connect_ex(("127.0.0.1", port)) == 0:
                        raise AdapterError(ErrorCode.DENIED, f"已有测试占用端口 {port}")
        except BlockingIOError:
            self.file.close()
            raise AdapterError(ErrorCode.DENIED, "设备已被占用") from None
        except BaseException:
            self.file.close()
            raise
        return self

    def __exit__(self, *exc):
        self.file.close()

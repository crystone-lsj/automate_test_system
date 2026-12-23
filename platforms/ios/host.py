"""USB discovery and exclusive access shared by setup and execution."""
import fcntl
import hashlib
import json
import os
import asyncio
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from device.contract import AdapterError, ErrorCode

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".ios-smoke-tools" / "m1"
APP = "com.student.learnwhat"
WDA = os.environ.get("IOS_SMOKE_WDA_BUNDLE_ID", APP + ".wda")
IOS_DEVICE_TYPES = frozenset({"iPhone", "iPad"})


def _walk_dicts(value):
    """Yield nested dictionaries so CoreDevice schema changes remain readable."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _first_value(item, keys):
    for mapping in _walk_dicts(item):
        for key in keys:
            if key in mapping and mapping[key] not in (None, ""):
                return mapping[key]
    return None


def _device_type(item):
    value = _first_value(item, ("deviceType", "productType", "marketingName"))
    text = str(value or "")
    for device_type in IOS_DEVICE_TYPES:
        if text == device_type or text.startswith(device_type + " "):
            return device_type
    return ""


def _transport_type(item):
    value = _first_value(item, ("transportType", "transport", "connectionType"))
    text = str(value or "").strip().lower().replace("-", "")
    if text in {"wired", "usb", "usbc", "usbconnection"}:
        return "wired"
    return text


def _device_identifier(item):
    value = _first_value(item, ("udid", "deviceIdentifier", "identifier"))
    return str(value or "")


def _compat_device(item):
    """Expose the fields used by the runner across CoreDevice JSON versions."""
    hardware = dict(item.get("hardwareProperties") or {})
    connection = dict(item.get("connectionProperties") or {})
    hardware.setdefault("deviceType", _device_type(item))
    hardware.setdefault("udid", _device_identifier(item))
    connection.setdefault("transportType", _transport_type(item))
    normalized = dict(item)
    normalized["hardwareProperties"] = hardware
    normalized["connectionProperties"] = connection
    return normalized


def _is_available_device(item):
    """Return whether CoreDevice exposes a usable connection for the device."""
    link = item.get("connectionProperties") or {}
    transport = link.get("transportType")
    if not transport:
        # CoreDevice lists previously paired but currently unavailable devices
        # without a transportType. They must not be selected for a run.
        return False
    return str(link.get("tunnelState", "")).lower() != "unavailable"


def _usbmux_devices():
    """Discover currently attached iOS devices through the USBMux socket.

    CoreDevice is a separate macOS service. It can be unavailable or stuck in
    ``connecting`` while the phone is already usable through usbmuxd. Keep this
    probe small and self-contained so the runner can still start in that state.
    """
    async def read_devices():
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.usbmux import list_devices

        result = []
        for mux in await list_devices():
            serial = str(getattr(mux, "serial", "") or "")
            if not serial:
                continue
            try:
                async with await create_using_usbmux(serial=serial, autopair=False) as client:
                    device_type = str(await client.get_value(key="DeviceClass") or "")
            except Exception:
                # A device that is visible to usbmuxd but cannot answer
                # Lockdown is not ready for a WDA session yet.
                continue
            if device_type not in IOS_DEVICE_TYPES:
                continue
            result.append({
                "hardwareProperties": {"deviceType": device_type, "udid": serial},
                "connectionProperties": {"transportType": "wired", "source": "usbmux"},
                "identifier": serial,
            })
        return result

    try:
        return asyncio.run(asyncio.wait_for(read_devices(), 12))
    except Exception:
        return []


def devicectl(*args, timeout=20, retries=0):
    last = None
    for attempt in range(retries + 1):
        output_dir = None
        try:
            # Recent Xcode versions only support JSON output to a real file.
            # Older versions accepted "-" and wrote JSON to stdout. Use a
            # temporary file first, then retain stdout parsing as a fallback.
            output_dir = tempfile.TemporaryDirectory(prefix="learnwhat-devicectl-")
            output_path = Path(output_dir.name) / "result.json"
            data = subprocess.check_output(
                ["xcrun", "devicectl", *args, "--json-output", str(output_path), "--quiet"],
                stderr=subprocess.PIPE, timeout=timeout)
            if output_path.is_file() and output_path.stat().st_size:
                payload = json.loads(output_path.read_text(encoding="utf-8"))
            else:
                payload = json.loads(data)
            return payload["result"]
        except subprocess.TimeoutExpired as exc:
            detail = (exc.stderr or b"").decode(errors="ignore") if isinstance(exc.stderr, bytes) \
                else str(exc.stderr or "")
            message = ("CoreDeviceService 初始化超时：请从已登录用户的终端运行，"
                       "并确认 Xcode 设备服务可访问"
                       if "CoreDeviceService" in detail or "CoreDevice" in detail
                       else "devicectl")
            last = AdapterError(ErrorCode.TIMEOUT, message)
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode(errors="ignore") if isinstance(exc.stderr, bytes) \
                else str(exc.stderr or "")
            if "CoreDeviceService" in detail or "CoreDevice" in detail:
                last = AdapterError(
                    ErrorCode.OFFLINE,
                    "CoreDeviceService 初始化失败：请从已登录用户的终端运行，"
                    "并确认 Xcode 设备服务可访问")
            else:
                last = AdapterError(ErrorCode.OFFLINE,
                                    "devicectl: 检查 Xcode、USB、开发者模式和设备信任")
        except (OSError, ValueError, KeyError):
            last = AdapterError(ErrorCode.OFFLINE,
                                "devicectl: 检查 Xcode、USB、开发者模式和设备信任")
        finally:
            if output_dir is not None:
                output_dir.cleanup()
        if attempt < retries:
            time.sleep(.8 * (attempt + 1))
    raise last or AdapterError(ErrorCode.OFFLINE)


def discover_devices():
    """Return available physical iOS phones and tablets from CoreDevice.

    Pairing state is deliberately not used as the discovery filter. On some
    Xcode/CoreDevice versions a trusted USB device omits that field or reports
    it after the first info request. Installation and WDA startup still return
    a precise error when the device is locked or not trusted.
    """
    if sys.version_info[:2] != (3, 12) or sys.platform != "darwin":
        raise AdapterError(ErrorCode.MISSING, "macOS + Python 3.12")
    # USBMux is the source of truth for a physical USB connection. It does not
    # depend on CoreDeviceService and therefore remains usable when `devicectl`
    # reports an initialization timeout.
    usb = _usbmux_devices()
    if usb:
        return usb

    matches = []
    for raw_item in devicectl("list", "devices", retries=2)["devices"]:
        item = _compat_device(raw_item)
        hw, link = item["hardwareProperties"], item["connectionProperties"]
        if (hw.get("deviceType") in IOS_DEVICE_TYPES
                and _is_available_device(item)
                and hw.get("udid")):
            matches.append(item)
    return matches


def discover(kind):
    matches = [item for item in discover_devices()
               if item.get("hardwareProperties", {}).get("deviceType") == kind]
    if len(matches) != 1:
        found = ", ".join(item.get("hardwareProperties", {}).get("deviceType", "未知")
                           for item in matches) or "无"
        raise AdapterError(ErrorCode.TARGET,
                           f"需要一台可用的 {kind}，发现 {len(matches)} 台（{found}）")
    return matches[0]["hardwareProperties"]["udid"]


def installed(udid):
    """Read user apps through Tapwright's device tunnel.

    CoreDevice can remain in ``connecting`` while USB and the developer
    tunnel are already usable. Querying through Tapwright avoids turning that
    transient CoreDevice state into a startup failure. Keep devicectl as a
    fallback for environments without the bundled Tapwright runtime.
    """
    try:
        os.environ.setdefault("TAPWRIGHT_HOME", str(CACHE / "tapwright"))
        from tapwright.device import Device

        async def read_apps():
            device = Device(udid=udid, log=lambda *_: None)
            try:
                await asyncio.wait_for(device.connect(), 45)
                return await asyncio.wait_for(device.user_apps(), 45)
            finally:
                await device.close()

        apps = asyncio.run(read_apps())
        return {a["bundle_id"]: str(a.get("build", "")) for a in apps
                if a.get("bundle_id")}
    except Exception:
        apps = devicectl("device", "info", "apps", "--device", udid, timeout=30, retries=0)["apps"]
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

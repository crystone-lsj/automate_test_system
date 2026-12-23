"""Build WDA from a pinned source archive, or install an explicitly selected IPA."""
import argparse
import asyncio
import base64
import hashlib
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tarfile
import tempfile
import zipfile

from device.contract import AdapterError, ErrorCode
from .host import APP, CACHE, WDA, DeviceLease, discover, installed

VERSION = "17.2.1"
INTEGRITY = "sha512-2+R3GpDIVnzBF06JnIYH4twzhK2bNQSADuzccfYzsnfuVIso/tu+jBtMDnNE3t1pknNTjGpK/mnfgTBo5vdogA=="
ARCHIVE = f"appium-webdriveragent-{VERSION}.tgz"


def source(folder):
    archive = CACHE / ARCHIVE
    if not archive.exists():
        dest = folder / ARCHIVE
        subprocess.run(["curl", "-fsSL", "--max-time", "60", "-o", dest,
                        f"https://registry.npmjs.org/appium-webdriveragent/-/{ARCHIVE}"], check=True)
    else:
        dest = archive
    digest = base64.b64encode(hashlib.sha512(dest.read_bytes()).digest()).decode()
    if "sha512-" + digest != INTEGRITY:
        raise AdapterError(ErrorCode.DENIED, "WDA 源码摘要不匹配")
    if dest != archive:
        dest.replace(archive)
    with tarfile.open(archive) as package:
        package.extractall(folder, filter="data")
    return folder / "package" / "WebDriverAgent.xcodeproj"


def _signing_failure_message():
    """Turn an xcodebuild signing failure into an actionable startup error."""
    log_path = CACHE / "build.log"
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "WDA 签名失败；请在 Xcode 中登录 Apple 开发团队并检查签名配置"

    lower = text.lower()
    if "no accounts" in lower or "invalid credentials in keychain" in lower:
        return ("WDA 签名失败：Xcode 当前没有可用的开发者账号凭据。"
                "请打开 Xcode > Settings > Accounts，移除并重新登录 Apple 开发团队，"
                "再重新运行测试。"
                f"详细日志：{log_path}")
    if "no profiles for" in lower or "provisioning profiles" in lower:
        return ("WDA 签名失败：没有匹配 WDA Bundle ID 的 iOS Development 描述文件。"
                "请在 Xcode 中登录团队并启用 Automatically manage signing，"
                "确认设备已信任且允许注册。"
                f"详细日志：{log_path}")
    if "errsecinternalcomponent" in lower or "unable to build chain" in lower:
        identity = re.search(r'Signing Identity:\s+"([^"]+)"', text)
        profile = re.search(r'Provisioning Profile:\s+"([^"]+)"', text)
        details = []
        if identity:
            details.append(f"证书：{identity.group(1)}")
        if profile:
            details.append(f"描述文件：{profile.group(1)}")
        suffix = "；".join(details)
        if suffix:
            suffix += "；"
        return (f"WDA 签名失败：{suffix}证书链或私钥不可用（errSecInternalComponent）。"
                "请在本机 Xcode > Settings > Accounts 重新登录团队，"
                "确认 Apple Development 证书包含私钥，并在钥匙串中信任 Apple WWDR。"
                f"详细日志：{log_path}")
    if "code sign failed" in lower or "codesign" in lower:
        return (f"WDA 代码签名失败，请检查 Apple Development 证书、私钥和设备描述文件。"
                f"详细日志：{log_path}")
    return f"WDA 构建失败，请查看详细日志：{log_path}"


def build_wda(team):
    if not re.fullmatch("[A-Z0-9]{10}", team) or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", WDA) or WDA.endswith(".xctrunner"):
        raise AdapterError(ErrorCode.MISSING, "请设置 IOS_SMOKE_XCODE_TEAM_ID 及不含 .xctrunner 的 WDA Bundle ID")
    CACHE.mkdir(parents=True, exist_ok=True)
    derived = CACHE / "DerivedData"
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        project = source(Path(tmp))
        pbx = project / "project.pbxproj"
        original = pbx.read_text()
        key = "PRODUCT_BUNDLE_IDENTIFIER = com.facebook.WebDriverAgentRunner;"
        if key not in original:
            raise AdapterError(ErrorCode.MISSING, "找不到 WDA 签名目标")
        pbx.write_text(original.replace(key, f"PRODUCT_BUNDLE_IDENTIFIER = {WDA};"))
        # Xcode's iOS cross-compilation rejects host include paths such as
        # /usr/local/include when they arrive through CPATH-like variables.
        # They are unrelated to the pinned WDA source and make the build fail
        # before Objective-C compilation starts.
        build_env = os.environ.copy()
        for name in ("CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "OBJC_INCLUDE_PATH", "SDKROOT"):
            build_env.pop(name, None)
        try:
            with (CACHE / "build.log").open("w") as log:
                subprocess.run(["xcodebuild", "-project", project, "-scheme", "WebDriverAgentRunner",
                                "-configuration", "Debug", "-destination", "generic/platform=iOS",
                                "-derivedDataPath", derived, f"DEVELOPMENT_TEAM={team}",
                                "CODE_SIGN_STYLE=Automatic", "-allowProvisioningUpdates",
                               "-allowProvisioningDeviceRegistration", "build-for-testing"],
                               stdout=log, stderr=subprocess.STDOUT, timeout=360, check=True,
                               env=build_env)
        except subprocess.CalledProcessError:
            raise AdapterError(ErrorCode.DENIED, _signing_failure_message()) from None
        except subprocess.TimeoutExpired:
            raise AdapterError(ErrorCode.TIMEOUT,
                               f"WDA 构建超时，详细日志：{CACHE / 'build.log'}") from None
    app = derived / "Build/Products/Debug-iphoneos/WebDriverAgentRunner-Runner.app"
    if plistlib.loads((app / "Info.plist").read_bytes())["CFBundleIdentifier"] != WDA + ".xctrunner":
        raise AdapterError(ErrorCode.DENIED, "WDA 构建标识错误")
    try:
        subprocess.run(["codesign", "--verify", "--deep", "--strict", app],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        raise AdapterError(ErrorCode.DENIED,
                           "WDA 已构建但签名校验失败：证书链或私钥不可用；"
                           f"详细日志：{CACHE / 'build.log'}") from None
    return app


def ipa_build(path):
    if path.suffix.lower() != ".ipa":
        raise AdapterError(ErrorCode.DENIED, "请选择测试 IPA")
    with zipfile.ZipFile(path) as ipa:
        entries = [name for name in ipa.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name)]
        if len(entries) != 1:
            raise AdapterError(ErrorCode.TARGET, "IPA 主应用不唯一")
        info = plistlib.loads(ipa.read(entries[0]))
    if info.get("CFBundleIdentifier") != APP or info.get("CFBundleSupportedPlatforms") != ["iPhoneOS"]:
        raise AdapterError(ErrorCode.DENIED, "非学什么真机包")
    return str(info["CFBundleVersion"])


def install_with_tapwright(serial, packages):
    """Install WDA and the test app through the Tapwright device tunnel.

    This path uses pymobiledevice3's streaming zip conduit. It works over the
    USB mux even when CoreDevice/devicectl is still reporting ``connecting``.
    """
    os.environ.setdefault("TAPWRIGHT_HOME", str(CACHE / "tapwright"))
    try:
        from tapwright.device import Device
        from pymobiledevice3.services.installation_proxy import InstallationProxyService
        from pymobiledevice3.services.streaming_zip_conduit import StreamingZipConduitService
    except ImportError as exc:
        raise AdapterError(ErrorCode.MISSING, f"Tapwright 安装组件不可用：{exc}") from None

    async def install_all():
        device = Device(udid=serial, log=lambda *_: None)
        try:
            print("正在通过 Tapwright 建立设备通道", flush=True)
            await asyncio.wait_for(device.connect(), 45)
            print(f"设备通道：Tapwright + {device.via}", flush=True)
            for label, path, developer in packages:
                print(f"{label}安装开始", flush=True)
                last = -10

                def progress(value):
                    nonlocal last
                    if value >= 100 or value - last >= 10:
                        print(f"{label}安装进度 {value}%", flush=True)
                        last = value

                # WDA is a developer test runner and must use the streaming
                # conduit. The customer IPA uses installation_proxy. On the
                # current iOS build the streaming customer install reaches 100%
                # upload but never emits its final DataComplete response.
                service_type = StreamingZipConduitService if developer else InstallationProxyService
                async with service_type(device.rsd) as service:
                    if developer:
                        operation = service.install(path, developer=True, handler=progress)
                    else:
                        operation = service.install_from_local(path, handler=progress)
                    await asyncio.wait_for(operation, 240)
            apps = await asyncio.wait_for(device.user_apps(), 45)
            return {a["bundle_id"]: str(a.get("build", "")) for a in apps
                    if a.get("bundle_id")}
        finally:
            await device.close()

    try:
        return asyncio.run(install_all())
    except asyncio.TimeoutError:
        raise AdapterError(ErrorCode.TIMEOUT, "Tapwright 设备连接或安装超时") from None
    except AdapterError:
        raise
    except Exception as exc:
        raise AdapterError(ErrorCode.OFFLINE,
                           f"Tapwright 设备安装失败：{type(exc).__name__}: {exc}") from None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=["iPhone", "iPad"], default="iPhone")
    parser.add_argument("--build-wda", action="store_true")
    parser.add_argument("--install-wda", action="store_true")
    parser.add_argument("--ipa", type=Path, help="安装指定 IPA")
    args = parser.parse_args()
    build = ipa_build(args.ipa) if args.ipa else None
    runner = None
    serial = None
    existing_apps = {}
    if args.install_wda or build:
        serial = discover(args.device)
        try:
            existing_apps = installed(serial)
        except Exception:
            # Installation will produce the more precise device error below.
            existing_apps = {}
    if args.build_wda or args.install_wda:
        print(f"WDA 签名构建开始，日志：{CACHE / 'build.log'}", flush=True)
        try:
            runner = build_wda(os.environ.get("IOS_SMOKE_XCODE_TEAM_ID", ""))
        except AdapterError as error:
            # A previously installed WDA is enough to start a run. Reuse it
            # when the local signing chain is temporarily unavailable, while
            # preserving the build error if no usable runner exists on device.
            recoverable_signing_error = any(
                marker in str(error) for marker in ("签名失败", "代码签名失败", "构建失败")
            )
            if (args.install_wda and recoverable_signing_error
                    and WDA + ".xctrunner" in existing_apps):
                print("WDA 本次签名失败，设备上已有同 Bundle ID 的 WDA，复用已安装版本。",
                      flush=True)
            else:
                raise
        else:
            print("WDA 签名构建完成", flush=True)
    if not args.install_wda and not build:
        if not args.build_wda:
            parser.error("指定 --build-wda、--install-wda 或 --ipa")
        return
    if serial is None:
        serial = discover(args.device)
    with DeviceLease(serial):
        packages = []
        if args.install_wda and runner is not None:
            packages.append(("WDA ", runner, True))
        reuse_app = bool(build and existing_apps.get(APP) == build)
        if reuse_app:
            print(f"学什么已安装且构建号一致，跳过重新安装 {build}", flush=True)
        elif build:
            packages.append(("学什么 ", args.ipa.resolve(), False))
        apps = install_with_tapwright(serial, packages) if packages else dict(existing_apps)
        if args.install_wda:
            installed_apps = apps if runner is not None else {WDA + ".xctrunner": existing_apps[WDA + ".xctrunner"]}
            if WDA + ".xctrunner" not in installed_apps:
                raise AdapterError(ErrorCode.MISSING, "未找到安装的 WDA")
            print("WDA 安装完成" if runner is not None else "WDA 已复用设备上的安装版本", flush=True)
        if build:
            installed_apps = apps if not reuse_app else {**existing_apps, **apps}
            if installed_apps.get(APP) != build:
                raise AdapterError(ErrorCode.MISSING, "安装后构建号不一致")
            print("学什么已复用设备上的安装版本" if reuse_app else "学什么安装完成", build, flush=True)


if __name__ == "__main__":
    try:
        main()
    except (AdapterError, OSError, subprocess.SubprocessError, zipfile.BadZipFile,
            plistlib.InvalidFileException, KeyError) as exc:
        raise SystemExit(str(exc) if isinstance(exc, AdapterError) else
                         f"准备失败：{type(exc).__name__}，构建日志位于 {CACHE}/build.log") from None

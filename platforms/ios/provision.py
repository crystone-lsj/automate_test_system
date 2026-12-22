"""Build WDA from a pinned source archive, or install an explicitly selected IPA."""
import argparse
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
from .host import APP, CACHE, WDA, DeviceLease, devicectl, discover, installed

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
        with (CACHE / "build.log").open("w") as log:
            subprocess.run(["xcodebuild", "-project", project, "-scheme", "WebDriverAgentRunner",
                            "-configuration", "Debug", "-destination", "generic/platform=iOS",
                            "-derivedDataPath", derived, f"DEVELOPMENT_TEAM={team}",
                            "CODE_SIGN_STYLE=Automatic", "-allowProvisioningUpdates",
                           "-allowProvisioningDeviceRegistration", "build-for-testing"],
                           stdout=log, stderr=subprocess.STDOUT, timeout=360, check=True,
                           env=build_env)
    app = derived / "Build/Products/Debug-iphoneos/WebDriverAgentRunner-Runner.app"
    if plistlib.loads((app / "Info.plist").read_bytes())["CFBundleIdentifier"] != WDA + ".xctrunner":
        raise AdapterError(ErrorCode.DENIED, "WDA 构建标识错误")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=["iPhone", "iPad"], default="iPhone")
    parser.add_argument("--build-wda", action="store_true")
    parser.add_argument("--install-wda", action="store_true")
    parser.add_argument("--ipa", type=Path, help="安装指定 IPA")
    args = parser.parse_args()
    build = ipa_build(args.ipa) if args.ipa else None
    if args.build_wda or args.install_wda:
        runner = build_wda(os.environ.get("IOS_SMOKE_XCODE_TEAM_ID", ""))
        print("WDA 签名构建完成")
    if not args.install_wda and not build:
        if not args.build_wda:
            parser.error("指定 --build-wda、--install-wda 或 --ipa")
        return
    serial = discover(args.device)
    with DeviceLease(serial):
        if args.install_wda:
            devicectl("device", "install", "app", "--device", serial, str(runner), timeout=120)
            if WDA + ".xctrunner" not in installed(serial):
                raise AdapterError(ErrorCode.MISSING, "未找到安装的 WDA")
            print("WDA 安装完成")
        if build:
            devicectl("device", "install", "app", "--device", serial, str(args.ipa.resolve()), timeout=180)
            if installed(serial).get(APP) != build:
                raise AdapterError(ErrorCode.MISSING, "安装后构建号不一致")
            print("学什么安装完成", build)


if __name__ == "__main__":
    try:
        main()
    except (AdapterError, OSError, subprocess.SubprocessError, zipfile.BadZipFile,
            plistlib.InvalidFileException, KeyError) as exc:
        raise SystemExit(str(exc) if isinstance(exc, AdapterError) else
                         f"准备失败：{type(exc).__name__}，构建日志位于 {CACHE}/build.log") from None

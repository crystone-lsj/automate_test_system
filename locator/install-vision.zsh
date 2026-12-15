#!/bin/zsh
set -eu
root=${0:A:h:h}
tools="$root/.ios-smoke-tools"
mkdir -p "$tools/swift-module-cache"
/usr/bin/python3 -m venv "$tools/vision"
"$tools/vision/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: -r "$root/locator/requirements.txt"
key=$(/usr/bin/shasum -a 256 "$root/locator/recognize.swift" | /usr/bin/cut -c1-12)
/usr/bin/xcrun swiftc -module-cache-path "$tools/swift-module-cache" "$root/locator/recognize.swift" -o "$tools/ocr-$key"
print '已准备 Apple Vision 和 OpenCV 本地识别。'

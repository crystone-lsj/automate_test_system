#!/bin/zsh
set -euo pipefail

project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
load_local_signing

find_python() {
  local candidate
  for candidate in \
    "${IOS_SMOKE_PYTHON:-}" \
    "$project_dir/.ios-smoke-tools/runner-venv/bin/python" \
    "$project_dir/.ios-smoke-tools/ft-tw-poc/bin/python" \
    "$(command -v python3.12 2>/dev/null || true)" \
    "$(command -v python3 2>/dev/null || true)"; do
    if [[ -x "$candidate" ]] && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)' 2>/dev/null; then
      python_bin="$candidate"
      return 0
    fi
  done
  print -u2 '需要 Python 3.12。请先运行「安装学什么测试环境.command」。'
  return 1
}

find_python

if (( $# > 1 )); then
  print -u2 '请只传入一个 IPA 文件。'
  exit 2
fi

if (( $# == 1 )); then
  ipa=$1
else
  ipa=$(/usr/bin/osascript <<'APPLESCRIPT'
use scripting additions
try
  set selectedIPA to choose file of type {"ipa"} with prompt "选择要在 iPhone 或 iPad 上测试的「学什么」IPA"
  return POSIX path of selectedIPA
on error number -128
  return ""
end try
APPLESCRIPT
  )
  [[ -n "$ipa" ]] || exit 0
fi
ipa=${ipa:A}
if [[ ! -f "$ipa" || ${ipa:l} != *.ipa ]]; then
  print -u2 '请选择一个有效的 .ipa 文件。'
  exit 2
fi
if [[ -n ${IOS_SMOKE_EXPECTED_BYTES:-} ]]; then
  if [[ ! ${IOS_SMOKE_EXPECTED_BYTES} =~ '^[0-9]+$' ]]; then
    print -u2 'TeamCity 产物大小无效。'
    exit 2
  fi
  ipa_bytes=$(/usr/bin/stat -f '%z' "$ipa")
  if [[ "$ipa_bytes" != "$IOS_SMOKE_EXPECTED_BYTES" ]]; then
    print -u2 '下载文件大小与这次构建的产物不匹配。'
    exit 2
  fi
fi

if [[ -n ${IOS_SMOKE_DEVICE:-} ]]; then
  device=$IOS_SMOKE_DEVICE
  if [[ "$device" != iPhone && "$device" != iPad ]]; then
    print -u2 'IOS_SMOKE_DEVICE 只能是 iPhone 或 iPad。'
    exit 2
  fi
else
  device=$(cd "$project_dir" && "$python_bin" - <<'PY'
from platforms.ios.host import discover_devices

try:
    matches = discover_devices()
except Exception as error:
    raise SystemExit(str(error))

if len(matches) != 1:
    found = ", ".join(item.get("hardwareProperties", {}).get("deviceType", "未知")
                       for item in matches) or "无"
    raise SystemExit(f"需要恰好一台可用的 iPhone 或 iPad，当前发现 {len(matches)} 台（{found}）。")
print(matches[0]["hardwareProperties"]["deviceType"])
PY
  ) || exit 1
fi
case_repo=${IOS_TEST_CASE_REPO:-$project_dir/学什么测试用例仓库}
if [[ "$case_repo" == "~/"* ]]; then
  case_repo="$HOME/${case_repo#\~/}"
fi
if [[ ! -d "$case_repo" || ! -f "$case_repo/suites.yaml" ]]; then
  print -u2 '找不到 YAML 用例仓库或 suites.yaml。'
  exit 2
fi

lock_dir="$project_dir/.ios-smoke-tools/one-click.lock"
if ! mkdir "$lock_dir" 2>/dev/null; then
  print -u2 '已有一轮测试在运行，请等它结束后再启动。'
  exit 1
fi
print -r -- "$$" > "$lock_dir/pid"
trap 'rm -f "$lock_dir/pid"; rmdir "$lock_dir" 2>/dev/null || true' EXIT

cd "$project_dir"
build=$($python_bin - "$ipa" <<'PY'
from pathlib import Path
import sys
from platforms.ios.provision import ipa_build
print(ipa_build(Path(sys.argv[1])))
PY
)

print "测试设备：$device"
print "测试包构建：$build"
print '正在校验签名 WDA，并检查测试 IPA 是否已安装。'
if [[ ${IOS_SMOKE_SKIP_WDA_INSTALL:-0} == 1 ]]; then
  "$python_bin" -m platforms.ios.provision --device "$device" --ipa "$ipa"
else
  "$python_bin" -m platforms.ios.provision --device "$device" --install-wda --ipa "$ipa"
fi

typeset -a runner_options
runner_options=(--platform ios --device "$device" --build "$build" --cases "$case_repo" --reports "$project_dir/reports")
if [[ -n ${IOS_TEST_CASE:-} ]]; then
  IFS=',' read -rA requested <<< "$IOS_TEST_CASE"
  for case_id in $requested; do
    runner_options+=(--case "$case_id")
  done
else
  runner_options+=(--interactive)
fi

runner_status=0
"$python_bin" -m runner "${runner_options[@]}" || runner_status=$?
exit "$runner_status"

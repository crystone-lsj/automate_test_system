#!/bin/zsh
set -euo pipefail
umask 077

project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
load_local_signing

if ! /usr/bin/xcodebuild -version >/dev/null 2>&1; then
  print -u2 '请先安装并打开完整的 Xcode，完成首次初始化，并在 Xcode 设置里选好 Command Line Tools。'
  exit 1
fi

python_source=${IOS_SMOKE_PYTHON:-$(command -v python3.12 2>/dev/null || true)}
if [[ -z "$python_source" || ! -x "$python_source" ]]; then
  print -u2 '请安装 Python 3.12，或用 IOS_SMOKE_PYTHON 指定 Python 3.12 的绝对路径。'
  exit 1
fi
if ! "$python_source" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)'; then
  print -u2 '当前 Python 不是 3.12。'
  exit 1
fi

venv="$project_dir/.ios-smoke-tools/runner-venv"
if [[ ! -x "$venv/bin/python" ]]; then
  "$python_source" -m venv "$venv"
fi
"$venv/bin/python" -m pip install --disable-pip-version-check --requirement \
  "$project_dir/runner/requirements.lock" \
  --requirement "$project_dir/platforms/ios/requirements.lock"

config="$project_dir/.ios-smoke.local.zsh"
if [[ ! -f "$config" && -f "$project_dir/ios-smoke-signing.zsh" ]]; then
  config="$project_dir/ios-smoke-signing.zsh"
fi
if [[ ! -f "$config" ]]; then
  print '请输入 WebDriverAgent 的签名配置。'
  IFS= read -r 'team?Apple Team ID（10 位）：' || exit 1
  IFS= read -r 'wda?WDA Bundle ID（不带 .xctrunner）：' || exit 1
  if [[ ! "$team" =~ '^[A-Z0-9]{10}$' || ! "$wda" =~ '^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$' || "$wda" == *.xctrunner ]]; then
    print -u2 '请检查 Team ID 和 WDA Bundle ID。'
    exit 2
  fi
  printf 'export IOS_SMOKE_XCODE_TEAM_ID=%s\nexport IOS_SMOKE_WDA_BUNDLE_ID=%s\n' "$team" "$wda" > "$config"
  chmod 600 "$config"
fi

print 'Python 3.12、Tapwright、WDA 依赖和测试运行器已安装。'
print '首次运行时会由新启动器签名并安装 WDA，再安装测试 IPA。'
print '请接好并解锁测试 iPhone 或 iPad，然后运行「运行学什么冒烟.command」。'

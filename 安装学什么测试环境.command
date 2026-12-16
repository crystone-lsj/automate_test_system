#!/bin/zsh
set -euo pipefail

project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
load_local_signing
choose_test_node

if ! /usr/bin/xcodebuild -version 2>/dev/null; then
  print -u2 '请先安装并打开完整的 Xcode，完成首次初始化，并在 Xcode 设置里选好 Command Line Tools。'
  exit 1
fi

if ! command -v npm >/dev/null; then
  print -u2 '当前 Node 环境里没有 npm，请用包含 npm 的 Node.js 安装包。'
  exit 1
fi

config="$project_dir/.ios-smoke.local.zsh"
if [[ ! -f "$config" && -z ${IOS_SMOKE_XCODE_TEAM_ID:-} ]]; then
  print '请输入 WebDriverAgent 使用的签名配置。使用和当前项目相同的签名团队时，可以回车采用括号中的值。'
  IFS= read -r 'IOS_SMOKE_XCODE_TEAM_ID?Apple Team ID（3W9KTLBDU2）：' || exit 1
  IOS_SMOKE_XCODE_TEAM_ID=${IOS_SMOKE_XCODE_TEAM_ID:-3W9KTLBDU2}
  if [[ "$IOS_SMOKE_XCODE_TEAM_ID" == 3W9KTLBDU2 ]]; then
    IFS= read -r 'IOS_SMOKE_WDA_BUNDLE_ID?WDA Bundle ID（com.student.learnwhat.wda）：' || exit 1
    IOS_SMOKE_WDA_BUNDLE_ID=${IOS_SMOKE_WDA_BUNDLE_ID:-com.student.learnwhat.wda}
  else
    IFS= read -r 'IOS_SMOKE_WDA_BUNDLE_ID?请输入该团队可签名的 WDA Bundle ID：' || exit 1
  fi
  if [[ ! "$IOS_SMOKE_XCODE_TEAM_ID" =~ '^[A-Z0-9]{10}$' || ! "$IOS_SMOKE_WDA_BUNDLE_ID" =~ '^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$' || "$IOS_SMOKE_WDA_BUNDLE_ID" == *.xctrunner ]]; then
    print -u2 '请检查 Team ID 和 WDA Bundle ID。WDA Bundle ID 请填写不带 .xctrunner 的值。'
    exit 2
  fi
  printf 'export IOS_SMOKE_XCODE_TEAM_ID=%s\nexport IOS_SMOKE_WDA_BUNDLE_ID=%s\n' "$IOS_SMOKE_XCODE_TEAM_ID" "$IOS_SMOKE_WDA_BUNDLE_ID" > "$config"
fi

tools_dir="$project_dir/.ios-smoke-tools"
appium="$tools_dir/node_modules/.bin/appium"
export APPIUM_HOME="$tools_dir/drivers"

npm install --prefix "$tools_dir" --no-save --package-lock=false --no-audit --no-fund appium@4.0.2
installed_drivers=$("$appium" driver list --installed --json)
xcuitest_version=$(print -r -- "$installed_drivers" | "$node_bin" -p 'JSON.parse(require("node:fs").readFileSync(0, "utf8")).xcuitest?.version ?? ""')
if [[ "$xcuitest_version" != 13.8.6 ]]; then
  if [[ -n "$xcuitest_version" ]]; then
    "$appium" driver uninstall xcuitest
  fi
  "$appium" driver install xcuitest@13.8.6
fi
"$appium" driver doctor xcuitest
if [[ -f "$project_dir/agent/provider.mjs" ]]; then
  npm install --prefix "$tools_dir/codex" --no-save --package-lock=false --no-audit --no-fund @openai/codex-sdk@0.177.4 @openai/codex@0.177.4 || print -u2 'Codex SDK 未就绪，仍可使用 Responses 通道。'
fi
if [[ -f "$project_dir/locator/install-vision.zsh" ]]; then
  /bin/zsh "$project_dir/locator/install-vision.zsh" || print -u2 '视觉定位依赖未就绪，原生和 H5 定位仍可使用。可稍后运行 locator/install-vision.zsh 重试。'
fi
print '工具安装完成。接好并解锁测试 iPhone 或 iPad，然后双击「运行学什么冒烟.command」。'

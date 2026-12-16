#!/bin/zsh
set -eu

project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
load_local_signing
choose_test_node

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
  ipa_bytes=$(/usr/bin/stat -f '%z' "$ipa")
  if [[ "$ipa_bytes" != "$IOS_SMOKE_EXPECTED_BYTES" ]]; then
    print -u2 '下载文件大小与这次构建的产物不匹配。'
    exit 2
  fi
fi
if [[ ! -x "$project_dir/.ios-smoke-tools/node_modules/.bin/appium" ]]; then
  print -u2 '请先运行「安装学什么测试环境.command」。'
  exit 2
fi

default_case_repo="$project_dir/学什么测试用例仓库"
if [[ -z ${IOS_TEST_CASE_REPO:-} ]]; then
  print '请输入本地用例仓库的目录路径。'
  if [[ -d "$default_case_repo" ]]; then
    print -r -- "回车使用 $default_case_repo"
    IFS= read -r 'IOS_TEST_CASE_REPO?用例仓库路径：' || exit 1
    IOS_TEST_CASE_REPO=${IOS_TEST_CASE_REPO:-$default_case_repo}
  else
    IFS= read -r 'IOS_TEST_CASE_REPO?用例仓库路径：' || exit 1
  fi
fi
if [[ "$IOS_TEST_CASE_REPO" == '~/'* ]]; then
  IOS_TEST_CASE_REPO="$HOME/${IOS_TEST_CASE_REPO#\~/}"
fi
if [[ -z "$IOS_TEST_CASE_REPO" || ! -d "$IOS_TEST_CASE_REPO" ]]; then
  print -u2 '找不到用例仓库，请输入包含 suites.mjs 的文件夹路径。'
  exit 2
fi
export IOS_TEST_CASE_REPO=${IOS_TEST_CASE_REPO:A}

typeset -a runner_options
task_dir=
if [[ -z ${IOS_TEST_SUITE:-} ]]; then
  cd "$project_dir"
  task_dir=$(/usr/bin/mktemp -d "$project_dir/.ios-smoke-tools/task.XXXXXX")
  trap 'rm -f "$task_dir/task.json"; rmdir "$task_dir"' EXIT
  export IOS_BUSINESS_TASK="$task_dir/task.json"
  "$node_bin" "$project_dir/analysis/terminal.mjs" "$IOS_BUSINESS_TASK" || exit 2
  [[ -f "$IOS_BUSINESS_TASK" ]] || exit 0
  IOS_TEST_SUITE=$("$node_bin" -p 'JSON.parse(require("node:fs").readFileSync(process.env.IOS_BUSINESS_TASK,"utf8")).suite')
  runner_options+=(--interactive)
fi

lock_dir="$project_dir/.ios-smoke-tools/one-click.lock"
if ! mkdir "$lock_dir" 2>/dev/null; then
  print -u2 '已有一轮测试在运行，请等它结束后再启动。'
  exit 1
fi
trap 'rmdir "$lock_dir"; if [[ -n ${task_dir:-} ]]; then rm -f "$task_dir/task.json"; rmdir "$task_dir"; fi' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

runs_dir="$project_dir/reports"
mkdir -p "$runs_dir"
run_id=$(/bin/date +%Y%m%d-%H%M%S)
run_dir=$(/usr/bin/mktemp -d "$runs_dir/$run_id.XXXXXX")
report_xml="$run_dir/ios-smoke.xml"
report_html="$run_dir/index.html"

printf '测试包：%s\n' "${ipa:t}"
cd "$project_dir"
result=0
IOS_TEST_SUITE="$IOS_TEST_SUITE" IOS_SMOKE_REPORT_PATH="$report_xml" "$node_bin" "$project_dir/ios-ipa-smoke.mjs" "$ipa" "${runner_options[@]}" || result=$?

/usr/bin/python3 "$project_dir/ios-report.py" "$report_xml" "$report_html" "${ipa:t}" "$result"

printf '本地报告：%s\n' "$report_html"
if ! /usr/bin/open "$report_html"; then
  print -u2 '未能打开浏览器，请使用上面的报告路径。'
fi
exit "$result"

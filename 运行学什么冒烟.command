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
if [[ -z ${IOS_TEST_SUITE:-} ]]; then
  suite_lines=$("$node_bin" "$project_dir/ios-ipa-smoke.mjs" --list-regressions) || exit 2
  if [[ -z "$suite_lines" ]]; then
    print -u2 '用例仓库没有可运行的回归套件。'
    exit 2
  fi
  typeset -a suite_ids suite_titles
  while IFS=$'\t' read -r suite_id suite_title; do
    suite_ids+=("$suite_id")
    suite_titles+=("$suite_title")
  done <<< "$suite_lines"
  print '选择回归套件'
  for (( i = 1; i <= ${#suite_ids}; i++ )); do
    printf '  %s. %s\n' "$i" "${suite_titles[i]}"
  done
  IFS= read -r 'choice?输入编号（回车选第一项）：' || exit 1
  choice=${choice:-1}
  if [[ ! "$choice" =~ '^[1-9][0-9]{0,3}$' ]] || (( choice > ${#suite_ids} )); then
    print -u2 '请输入菜单中的编号。'
    exit 2
  fi
  IOS_TEST_SUITE=${suite_ids[choice]}
  runner_options+=(--interactive)
fi

lock_dir="$project_dir/.ios-smoke-tools/one-click.lock"
if ! mkdir "$lock_dir" 2>/dev/null; then
  print -u2 '已有一轮测试在运行，请等它结束后再启动。'
  exit 1
fi
trap 'rmdir "$lock_dir"' EXIT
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

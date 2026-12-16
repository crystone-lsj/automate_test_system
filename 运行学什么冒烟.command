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

/usr/bin/python3 - "$report_xml" "$report_html" "${ipa:t}" "$result" <<'PY'
from datetime import datetime
from html import escape
from pathlib import Path
import json
import re
import sys
import xml.etree.ElementTree as ET

xml_path, html_path = map(Path, sys.argv[1:3])
ipa_name, exit_code = sys.argv[3:5]
try:
    report = ET.parse(xml_path).getroot()
    device_info = {item.get('name'): item.get('value') for item in report.findall('properties/property')}
    if device_info.get('build'):
        ipa_name += f" · {device_info['device']} {device_info['os']} · {device_info['version']} ({device_info['build']})"
    tests = int(report.attrib.get('tests', '0'))
    failures = int(report.attrib.get('failures', '0'))
    errors = int(report.attrib.get('errors', '0'))
    skipped = int(report.attrib.get('skipped', '0'))
    empty = tests == 0
    optional_skips = len(report.findall('testcase/skipped[@type="optional"]'))
    passed = exit_code == '0' and tests > skipped and failures == 0 and errors == 0 and skipped == optional_skips
    details = []
    for case in report.findall('testcase'):
        outcome = next((case.find(tag) for tag in ('failure', 'error', 'skipped') if case.find(tag) is not None), None)
        outcome_label = '通过' if outcome is None else {'failure': '失败', 'error': '错误', 'skipped': '跳过'}[outcome.tag]
        outcome_message = '' if outcome is None else ' · ' + outcome.attrib.get('message', '')
        headline = escape(f"{outcome_label} · {case.attrib.get('name', '')}{outcome_message}")
        try:
            diagnostic = json.loads(case.findtext('system-out', '{}'))
        except ValueError:
            diagnostic = {}
        recorded_pages = diagnostic.get('pages') or []
        evidence = diagnostic.get('evidence') or {}
        live = evidence.get('page') or {}
        observed = (recorded_pages[-1].get('observed') or {}) if recorded_pages else {}
        screenshot = evidence.get('screenshot', '')
        proof = []
        if outcome is not None:
            title = live.get('title') or observed.get('title')
            url = live.get('url') or observed.get('url')
            last_page = recorded_pages[-1] if recorded_pages else {}
            if title or url:
                proof.append(escape('页面 ' + ' · '.join(filter(None, [title, url]))))
            if last_page.get('expected'):
                proof.append(escape('等待 ' + last_page['expected']))
            if observed.get('state'):
                proof.append(escape(observed['state']))
            if evidence.get('screenshotError'):
                proof.append(escape('截图采集失败 ' + evidence['screenshotError']))
            if re.fullmatch(r'evidence/failure-\d+\.png', screenshot):
                proof.append(f'<a href="{escape(screenshot)}">查看失败现场截图</a>')
        codex = diagnostic.get('codex') or {}
        replay = codex.get('trace')
        if replay:
            proof.append(escape(f"路径来源 {replay.get('origin')} · {replay.get('result') or '未生成新路径'} · {replay.get('path', '')}"))
            proof.extend(escape(item) for item in replay.get('warnings', []))
            if replay.get('fallback'):
                proof.append(escape(replay['fallback']))
            proof.extend(escape(f"{'✓' if e['passed'] else '✗'} {e['action']} · {e['ms']} ms") for e in replay['events'])
        recovery = codex.get('recovery')
        if recovery:
            proof.append(escape(f"AI 回合 {recovery['calls']} 次 · 已报告用量 {recovery['tokens']} tokens"))
            proof.extend(escape(item) for item in recovery.get('events', []))
            agent = recovery.get('agent') or {}
            for search in agent.get('searches', []):
                proof.append(escape(f"定位接管 · {search.get('surface','未确认页面')} · {search['target']} · 滚动 {len(search['actions'])} 次 · {search['status']}"))
            budget = agent.get('budget')
            if budget:
                proof.append(escape(f"本轮累计已知用量 {budget['tokens']}/{budget['limit']} tokens · 跳过重复联网 {budget['avoided']} 次"))
            if agent.get('records') or agent.get('diagnostics'):
                proof.append(escape(f"联网接管及诊断 {agent.get('provider', '')} · {agent['attempts']} 次 · 本地片段回放 {agent['replays']} 次 · 原断言通过 {agent['restored']} 次"))
                if agent.get('unknownUsage'):
                    proof.append(escape(f"有 {agent['unknownUsage']} 次调用的 Token 用量未知"))
                for change in agent.get('learning', []):
                    kind = '新增分支用例' if change['kind'] == 'branch' else '已补充原用例'
                    proof.append(escape(f"{kind} · {change['caseId']} · {change['steps']} 步 · {change['path']}"))
                for diagnosis in agent.get('diagnostics', []):
                    status = '已恢复' if diagnosis['status'] == 'recovered' else '保留失败'
                    optional = diagnosis.get('reason') == 'exploration'
                    if optional:
                        status = '导航已验证' if diagnosis['status'] == 'recovered' else '导航未验证，保留原读取结果'
                    details_text = ['可选导航' if optional else '异常诊断', status, diagnosis.get('source'), diagnosis.get('step'), diagnosis['message'], diagnosis.get('skip')]
                    if diagnosis.get('advice'):
                        details_text.append('模型建议 ' + diagnosis['advice'])
                    proof.append(escape(' · '.join(filter(None, details_text))))
                    original = diagnosis.get('screenshot', '')
                    if original != screenshot and re.fullmatch(r'evidence/failure-\d+\.png', original):
                        proof.append(f'<a href="{escape(original)}">查看恢复前截图</a>')
                for item in agent['records']:
                    if item.get('shared'):
                        proof.append(escape('跨套件导航复核 · ' + item['status']))
                    if item.get('extension'):
                        proof.append(escape('继续探索 · ' + item['extension']))
                    path = ' → '.join(step['action'] for step in item['actions'])
                    tools = ' → '.join(t['tool'] + ('' if t['ok'] else '（未执行）') for t in item.get('tools', []))
                    duration = f"{item.get('durationMs', 0) / 1000:.1f} 秒"
                    proof.append(escape(' · '.join(filter(None, [item['goal'], item['status'], duration, tools or path, item.get('reason'), item.get('script')]))))
            if recovery.get('script'):
                proof.append(escape('已补充恢复步骤 ' + recovery['script']))
        codex_trace = codex.get('file', '')
        if re.fullmatch(r'hw-01-codex-\d+\.json', codex_trace):
            proof.append(f'<a href="{escape(codex_trace)}">查看 Codex 操作轨迹</a>')
            proof.append(escape(f"Codex 决策与会话 {codex.get('agentMs', 0) / 1000:.2f} 秒 · 工具执行 {codex.get('deviceMs', 0) / 1000:.2f} 秒"))
            if codex.get('script'):
                proof.append(escape('已保存回归脚本 ' + codex['script']))
        rows = []
        for page in recorded_pages:
            heading = f"{page.get('title', '')} · {page.get('elapsedMs', 0) / 1000:.2f} / {page.get('timeoutMs', 0) / 1000:g} 秒"
            if page.get('pausedMs'):
                heading += f" · 接管另计 {page['pausedMs'] / 1000:.2f} 秒"
            parts = [f'{name} {ms / 1000:.2f} 秒' for name, ms in page.get('commands', {}).items()]
            parts.extend(f"{step['label']} {step['elapsedMs'] / 1000:.2f} 秒" for step in page.get('steps', []))
            rows.append(f"<li>{escape(heading)}<div>{escape(' · '.join(parts))}</div></li>")
        trace = '<details><summary>页面和步骤耗时</summary><ul>' + ''.join(rows) + '</ul></details>' if rows else ''
        proof_html = '<div class="evidence">' + '<br>'.join(proof) + '</div>' if proof else ''
        details.append(f'<div class="case"><p>{headline}</p>{proof_html}{trace}</div>')
    detail = ''.join(details) or '<p>没有用例结果。</p>'
    suite_title = report.attrib.get('name', '—')
    count = f'{tests} 条用例，{failures} 条失败，{errors} 条错误，{skipped} 条跳过'
    elapsed = f'{report.attrib.get("time", "—")} 秒'
    raw_link = '<a href="ios-smoke.xml">查看 JUnit XML</a>'
except (OSError, ValueError, ET.ParseError):
    empty = False
    passed = False
    detail = '<p>运行结束时没有生成可读取的 JUnit 报告。请查看终端输出。</p>'
    suite_title = '—'
    count = '—'
    elapsed = '—'
    raw_link = ''

label = '未执行用例' if empty else (('通过（含可选入口跳过）' if optional_skips else '通过') if passed else '失败')
color = '#087056' if passed else '#aa2834'
html_path.write_text(f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>学什么 · iOS 真机冒烟报告</title>
<style>
body {{ font: 16px/1.6 Inter, system-ui, sans-serif; background: #f5f6f9; color: #192235; margin: 0; }}
main {{ max-width: 720px; margin: 56px auto; box-sizing: border-box; padding: 32px; background: white; border-radius: 16px; }}
h1 {{ margin-top: 0; font-size: 26px; }}
strong {{ color: {color}; font-size: 21px; }}
dl {{ display: grid; grid-template-columns: 6em 1fr; gap: 8px 16px; margin: 24px 0; }}
dt {{ color: #515d70; }} dd {{ margin: 0; overflow-wrap: anywhere; }}
p {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
.case {{ border-top: 1px solid #e6e9ef; padding-bottom: 12px; }}
.evidence, details {{ margin: 8px 0; overflow-wrap: anywhere; }}
details li div {{ color: #515d70; }}
@media (max-width: 760px) {{ main {{ margin: 16px; padding: 20px; }} }}
</style>
</head>
<body><main>
<h1>学什么 iOS 真机冒烟</h1>
<strong>{label}</strong>
<dl>
<dt>测试包</dt><dd>{escape(ipa_name)}</dd>
<dt>套件</dt><dd>{escape(suite_title)}</dd>
<dt>结果</dt><dd>{escape(count)}</dd>
<dt>耗时</dt><dd>{escape(elapsed)}</dd>
<dt>完成时间</dt><dd>{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}</dd>
</dl>
{detail}
{raw_link}
</main></body>
</html>
''', encoding='utf-8')
PY

printf '本地报告：%s\n' "$report_html"
if ! /usr/bin/open "$report_html"; then
  print -u2 '未能打开浏览器，请使用上面的报告路径。'
fi
exit "$result"

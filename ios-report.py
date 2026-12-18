"""Render the runner's JUnit XML, including older reports, without device access."""
from collections import Counter
from html import escape
from datetime import datetime
from pathlib import Path
import json
import re
import sys
import xml.etree.ElementTree as ET


def dashboard(report):
    counts, totals = Counter(), Counter()
    sections = {name: [] for name in ['Agent 接管记录', '预期交互', '自主探索记录', '自动学习成果', '安全拦截记录']}
    for case in report.findall('testcase'):
        name = case.get('name', '')
        code = case.get('code') or name
        kind = case.get('kind') or ('startup' if name.startswith('本轮前置') else 'navigation' if name.startswith('独立分支') else 'business')
        status = '跳过' if case.find('skipped') is not None else '失败' if case.find('failure') is not None or case.find('error') is not None else '通过'
        counts[kind] += 1
        if kind == 'business':
            counts[status] += 1
        if status == '失败':
            counts['failure-'+(case.get('category') or 'unclassified')] += 1
        try:
            data = json.loads(case.findtext('system-out') or '{}')
        except ValueError:
            continue
        recovery = ((data.get('codex') or {}).get('recovery') or {})
        agent = recovery.get('agent') or {}
        for key in ['calls', 'tokens']:
            totals[key] += recovery.get(key, 0)
        for key in ['inputTokens', 'outputTokens', 'unknownUsage', 'replays']:
            totals[key] += agent.get(key, 0)
        budget = agent.get('budget') or {}
        totals['avoided'] = max(totals['avoided'],budget.get('avoided',0))
        totals['limit'] = max(totals['limit'],budget.get('limit') or 0)
        if 'limit' in budget and budget['limit'] is None:
            totals['unlimited'] = 1
        def add(section, *values):
            sections[section].append(' · '.join(str(v) for v in (code, *values) if v))
        for event in recovery.get('events', []):
            if event.startswith('预期交互'):
                add('预期交互', event)
        for direct in recovery.get('direct', []):
            add('Agent 接管记录', '主 Agent 直控', direct['reason'], direct.get('step'), direct['status'], f"{direct['ms']/1000:.1f} 秒")
            if direct['reason'] in ['unknown-page', 'new-entry']:
                add('自主探索记录', direct['reason'], direct.get('step'), direct['status'])
            for denial in direct.get('denials', []):
                add('安全拦截记录', denial.get('tool'), denial.get('reason'))
            totals['inputTokens'] += direct.get('inputTokens') or 0
            totals['outputTokens'] += direct.get('outputTokens') or 0
            if direct.get('calls') and direct.get('tokens') is None:
                totals['unknownUsage'] += 1
        for turn in recovery.get('planning', []):
            add('Agent 接管记录','主 Agent',turn['phase'],turn.get('surface'),turn.get('visual'),turn['action'],turn.get('outcome'),f"{turn['elapsedMs']/1000:.2f} 秒" if 'elapsedMs' in turn else None)
            totals['inputTokens'] += turn.get('inputTokens') or 0
            totals['outputTokens'] += turn.get('outputTokens') or 0
            if turn.get('tokens') is None:
                totals['unknownUsage'] += 1
        for item in agent.get('records', []):
            actions = item.get('actions', [])
            path = ' → '.join(a.get('target') or a.get('direction') or a['action'] for a in actions)
            if item.get('trigger') == 'expected-interaction':
                add('预期交互', item.get('source'), path, item.get('status'))
                for denial in item.get('denials', []):
                    add('安全拦截记录',denial.get('tool'),denial.get('reason'))
                continue
            add('Agent 接管记录', item.get('trigger') or item.get('goal'), (item.get('observation') or {}).get('surface'),
                item.get('status'), f'{len(actions)} 次动作', path, item.get('reason'))
            if item.get('goal') in ['branch','explore','feedback'] or item.get('extension') or item.get('exploration'):
                add('自主探索记录', path, item.get('extension'), item.get('status'))
            for denial in item.get('denials', []):
                level = denial.get('level')
                add('安全拦截记录',denial.get('tool'),f'L{level}' if level is not None else '',denial.get('reason'))
        for item in agent.get('pendingExplorations', []):
            add('自主探索记录',item.get('topic'),'已排队')
        for item in agent.get('learning', []):
            add('自动学习成果',item.get('kind'),item.get('caseId'),item.get('topic'),item.get('status'),f"{item.get('steps', 0)} 步")
        for item in agent.get('diagnostics', []):
            if not item.get('stepId'):
                add('Agent 接管记录',item.get('reason'),item.get('status'),item.get('message'))
    n = counts['business']
    ratio = f"{counts['通过']/n:.1%}" if n else '—'
    groups = {'inconclusive':'证据不足','business':'业务断言','feedback':'操作反馈','environment':'环境','execution':'执行','handoff':'支付交接','unclassified':'未分类'}
    breakdown = ' · '.join(f"{v} {counts['failure-'+k]}" for k,v in groups.items() if counts['failure-'+k]) or '无'
    # Failure category and test kind have separate counters (both can be business).
    summary = f'''<section><h2>测试执行概览</h2>
    <div class="metrics"><div>业务通过率<b>{ratio}</b></div><div>业务用例<b>{n}</b></div><div>通过<b>{counts['通过']}</b></div><div>失败<b>{counts['失败']}</b></div><div>跳过<b>{counts['跳过']}</b></div></div>
    <p>前置 {counts['startup']} · 独立导航 {counts['navigation']} · 独立探索 {counts['exploration']}，均不计入业务通过率。</p>
    <p>失败分类 · {breakdown}</p></section>'''
    summary += '<details><summary>Agent 活动与模型消耗</summary>'
    for title, rows in sections.items():
        content = ''.join('<li>'+escape(row)+'</li>' for row in rows)
        summary += f'<details><summary>{title} · {len(rows)}</summary><ul>{content or "<li>无记录</li>"}</ul></details>'
    remainder = max(0, totals['tokens']-totals['inputTokens']-totals['outputTokens'])
    return summary + f'''<section><h2>模型消耗统计</h2>
    <p>联网 {totals['calls']} 次 · 本地回放 {totals['replays']} 次 · 避免重复联网 {totals['avoided']} 次</p>
    <p>已知用量 {totals['tokens']:,} tokens · 预算 {'不限' if totals['unlimited'] else totals['limit'] or '未记录'}<br>输入 {totals['inputTokens']:,} · 输出 {totals['outputTokens']:,} · 未拆分 {remainder:,} · 用量未知 {totals['unknownUsage']} 次</p></section></details><h2>逐例执行证据</h2>'''

def gallery(evidence):
    seen = set()

    def card(item):
        path = item.get('screenshot') or ''
        caption = escape(' · '.join(filter(None, [item.get('reason'), item.get('stage'), item.get('time')])))
        if not re.fullmatch(r'evidence/(?:failure|stable|event|final)-[0-9]+\.png', path):
            return f'<p>{caption} · {escape(item["error"])}</p>' if item.get('error') else ''
        if path in seen:
            return ''
        seen.add(path)
        return (f'<figure><a href="{path}" target="_blank" rel="noopener">'
                f'<img loading="lazy" src="{path}" alt="{caption}">{caption}</a></figure>')

    final = card(evidence['final']) if evidence.get('final') else ''
    events = list(evidence.get('timeline') or [])
    for field, name in [('screenshot', '异常首帧'), ('stableScreenshot', '页面稳定后')]:
        events.append({'reason': name, 'screenshot': evidence.get(field)})
    before = len(seen)
    frames = ''.join(card(item) for item in events)
    count = len(seen) - before
    return (f'<div class="frames final">{final}</div>' if final else '') + (
        f'<details><summary>过程截图 · 异常与疑似异常 · {count} 张</summary><div class="frames">{frames}</div></details>' if frames else '')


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
    overview = dashboard(report)
    details = []
    for case in report.findall('testcase'):
        outcome = next((case.find(tag) for tag in ('failure', 'error', 'skipped') if case.find(tag) is not None), None)
        status = 'pass' if outcome is None else outcome.tag
        outcome_label = {'pass': '✅ 通过', 'failure': '❌ 失败', 'error': '❌ 错误', 'skipped': '⏭️ 跳过'}[status]
        message = '' if outcome is None else outcome.get('message', '')
        headline = (f'<h3><span class="status {status}">{outcome_label}</span>'
                    f'<span>{escape(case.get("name", ""))}</span></h3>')
        if message:
            headline += f'<p class="reason">{escape(message)}</p>'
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
            stable = evidence.get('stableScreenshot', '')
            if re.fullmatch(r'evidence/stable-\d+\.png', stable):
                proof.append(f'<a href="{escape(stable)}">查看稳定后截图</a>')
            elif evidence.get('stability'):
                proof.append(escape('未取得稳定截图 · ' + evidence['stability']['status']))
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
            for op in (recovery.get('agent') or {}).get('operations', []):
                proof.append(escape(f"业务操作 {op['attempt']} · {op['key']} · 设备 {op['command']} · 业务 {op['outcome']}"))
            for direct in recovery.get('direct', []):
                proof.append(escape(f"主 Agent 直控 · {direct['reason']} · {direct['status']} · {len(direct.get('actions', []))} 次设备操作 · {direct['ms']/1000:.1f} 秒"))
                for field, title in [('nextOperation', '当前待恢复操作'), ('followingStep', '恢复后脚本步骤')]:
                    step = direct.get(field) or {}
                    if step.get('action'):
                        proof.append(escape(f"{title} · {step.get('instruction') or step['action']} · 预期 {step.get('expected') or '原步骤检查'}"))
                for event in direct.get('tools', []):
                    proof.append(escape(f"直控工具 · {event['tool']} · {'完成' if event['ok'] else '未完成'}"))
                if direct.get('explanation'):
                    proof.append(escape(direct['explanation']))
            for check in recovery.get('verification', []):
                if check.get('action') == 'find-new-order' and check.get('status') == 'PASS':
                    proof.append(escape(f"订单核验通过 · 已找到目标订单，停止查找 · 匹配 {check['beforeMatches']} → {check['afterMatches']} · 滚动 {check.get('moves', 0)} 次 · {check['reason']}"))
                    continue
                proof.append(escape(f"订单复核 · {check['action']} · {check['status']} · {check['reason']} · 匹配 {check['beforeMatches']} → {check['afterMatches']} · 订单 {check['before']} → {check['after']} · 完整 {check['beforeComplete']} → {check['afterComplete']}"))
            review = recovery.get('assertionReview') or {}
            if review.get('kind') == 'page':
                proof.append(escape(f"断言取证 · {len(review['frames'])} 次观察 · {', '.join(review['decisions']) or '未滚动'}"))
                for frame in review['frames']:
                    proof.append(escape(f"{frame['surface']} · {frame['controls']} 个控件 · OCR {frame['ocrLines']} 行"))
            elif review:
                proof.append(escape(f"订单断言复核 · {review['result']} · 接口关联 {review.get('orderInList','unknown')} · {', '.join(review.get('decisions', []))}"))
                for i, frame in enumerate(review['frames'], 1):
                    proof.append(escape(f"复核 {i} · 目标 {'、'.join(frame.get('expectedTitles',[]))} · 应付 ¥{frame['expectedCents']/100:,.2f} · 下单前 {frame['before']} 笔 · 匹配 {frame['beforeMatches']} 笔 · 两种识别一致 {frame['aligned']}"))
                    for source in ['original','native','ocr']:
                        for card in frame.get(source, []):
                            proof.append(escape(f"{source} · {'、'.join(card.get('titles',[]))} · ¥{card['cents']/100:,.2f} · 金额匹配 {card['amountMatches']} · 课程 {', '.join(card['courses'])}"))
            monitor = recovery.get('monitor') or {}
            if monitor:
                proof.append(escape(f"本地监控 · 设备命令 {monitor['commands']} 次 · 最近完成 {' → '.join(monitor['completed']) or '暂无'}"))
            for record in (recovery.get('agent') or {}).get('records', []):
                observed = record.get('monitor') or {}
                if observed:
                    step = (observed.get('current') or {}).get('action') or '页面检查'
                    proof.append(escape(f"故障交接 · {step} · 前序 {' → '.join(observed['completed']) or '暂无'} · 探索 {len(record.get('exploration', []))} 步"))
            coverage = recovery.get('coverage') or {}
            if coverage:
                proof.append(escape(f"自主探索 · 导航记录 {len(coverage['edges'])} 条 · 未验证入口 {len(coverage['gaps'])} 个 · 已返回 {coverage['restored']} 次"))
                for edge in coverage['edges']:
                    proof.append(escape(f"导航 · {edge['from'][:8]} → {edge['to'][:8]} · {edge['action']} · {edge['result']}"))
                for variant in coverage.get('unobserved', []):
                    proof.append(escape(f"未观测数据条件 · {variant['action']} · {variant['value']}"))
                for gap in coverage['gaps']:
                    proof.append(escape(f"未验证入口 · {gap['entry']}"))
                for scenario in coverage['scenarios']:
                    proof.append(escape(f"候选场景 · {' → '.join(scenario['path'])} · {scenario['requirement']} · 待业务验证"))
            memory = recovery.get('memory') or {}
            if memory:
                proof.append(escape(f"任务记忆 · {'中断恢复' if memory.get('resumed') else '正常执行'} · 此前结束 {len(memory.get('finished', []))} 条 · 已尝试动作 {len(memory.get('attempts', []))} 次"))
                for rule in memory.get('rules', []):
                    proof.append(escape(f"已验证经验 · {rule['source']} · {rule['observed']} · {rule['text']}"))
            business = recovery.get('business') or {}
            if business:
                proof.append(escape('业务目标 · ' + (business.get('goal') or {}).get('goal','')))
                for src in business.get('sources',[]):
                    proof.append(escape('资料 · ' + ' · '.join(str(src[k]) for k in ['kind','name','revision','status'] if src.get(k))))
                for query in business.get('queries',[]):
                    origin = {'local':'运行器查询', 'planner':'主 Agent 查询', 'device-agent':'设备 Agent 查询'}.get(query.get('origin'), '证据查询')
                    proof.append(escape(f"{origin} · {query['scope']} · {query['count']} 项 · {', '.join(query['refs'])}"))
                for item in business.get('evidence',[]):
                    proof.append(escape('本轮关联 · ' if item.get('correlated') else '未确认关联 · ') + escape(str(item.get('operation',item.get('status','')))))
                if business.get('explanation'):
                    proof.append(escape(business['explanation']))
                if business.get('analysis'):
                    proof.append(escape('Agent 诊断建议 · '+business['analysis']+' · 保留原断言'))
            agent = recovery.get('agent') or {}
            for search in agent.get('searches', []):
                round_label = f"第 {search['round']}/2 轮检查" if search.get('round') else '定位接管'
                proof.append(escape(f"{round_label} · {search.get('surface','未确认页面')} · {search['target']} · 滚动 {len(search['actions'])} 次 · {search['status']}"))
            budget = agent.get('budget')
            if budget:
                proof.append(escape(f"本轮累计已知用量 {budget.get('tokens','—')}/{'不限' if budget.get('limit') is None else budget['limit']} tokens · 跳过重复联网 {budget.get('avoided',0)} 次"))
            if agent.get('records') or agent.get('diagnostics'):
                proof.append(escape(f"联网接管及诊断 {agent.get('provider', '')} · {agent['attempts']} 次 · 本地片段回放 {agent['replays']} 次 · 原断言通过 {agent['restored']} 次"))
                if agent.get('unknownUsage'):
                    proof.append(escape(f"有 {agent['unknownUsage']} 次调用的 Token 用量未知"))
                for change in agent.get('learning', []):
                    kind = {'branch': '新增分支用例', 'patch': '已补充原用例', 'feedback': '交互处理经验'}.get(change.get('kind'), '学习记录')
                    fields = [kind, change.get('caseId'), change.get('topic'), change.get('status'),
                              f"{change['steps']} 步" if 'steps' in change else '', change.get('path')]
                    proof.append(escape(' · '.join(str(value) for value in fields if value)))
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
            stats = page.get('stability')
            if stats:
                parts.append(f"页面稳定检查 {stats['checks']} 次 · 采样 {stats['reads']} 次 · 耗时 {stats['ms']/1000:.2f} 秒 · 超时 {stats['timeouts']} 次")
            parts.extend(f"{step['label']} {step['elapsedMs'] / 1000:.2f} 秒" for step in page.get('steps', []))
            rows.append(f"<li>{escape(heading)}<div>{escape(' · '.join(parts))}</div></li>")
        trace = (f'<details><summary>执行过程 · {len(rows)} 个页面阶段</summary><ol>'
                 + ''.join(rows) + '</ol></details>') if rows else ''
        proof_html = ('<details><summary>证据查询</summary><ul class="evidence">'
                      + ''.join(f'<li>{item}</li>' for item in proof) + '</ul></details>') if proof else ''
        details.append(f'<article class="case">{headline}{gallery(evidence)}{trace}{proof_html}</article>')
    detail = ''.join(details) or '<p>没有用例结果。</p>'
    suite_title = report.attrib.get('name', '—')
    count = f'{tests} 条用例，{failures} 条失败，{errors} 条错误，{skipped} 条跳过'
    elapsed = f'{report.attrib.get("time", "—")} 秒'
    raw_link = f'<a href="{escape(xml_path.name)}">查看 JUnit XML</a>'
except (OSError, ValueError, ET.ParseError):
    overview = ''
    empty = False
    passed = False
    detail = '<p>运行结束时没有生成可读取的 JUnit 报告。请查看终端输出。</p>'
    suite_title = '—'
    count = '—'
    elapsed = '—'
    raw_link = ''

label = '未执行用例' if empty else (('通过（含可选入口跳过）' if optional_skips else '通过') if passed else '失败')
if not empty:
    label = ('✅ ' if passed else '❌ ') + label
color = '#087056' if passed else '#aa2834'
html_path.write_text(f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>学什么 · iOS 真机冒烟报告</title>
<style>
body {{ font: 16px/1.6 Inter, system-ui, sans-serif; background: #f5f6f9; color: #192235; margin: 0; }}
main {{ max-width: 980px; margin: 56px auto; box-sizing: border-box; padding: 32px; background: white; border-radius: 16px; }}
h2 {{ font-size: 19px; margin: 24px 0 8px; }}
.metrics {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(106px,1fr)); gap:10px; }}
.metrics div {{ padding:12px; background:#f0f5fc; border-radius:10px; color:#42566f; }}
.metrics b {{ display:block; color:#17304f; font-size:22px; }}
summary {{ cursor:pointer; font-weight:600; }}
section + details,main > details {{ background:#f5f7fa; border-radius:8px; padding:10px 14px; }}
h1 {{ margin-top: 0; font-size: 26px; }}
strong {{ color: {color}; font-size: 21px; }}
dl {{ display: grid; grid-template-columns: 6em 1fr; gap: 8px 16px; margin: 24px 0; }}
dt {{ color: #515d70; }} dd {{ margin: 0; overflow-wrap: anywhere; }}
p {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
.case {{ border:1px solid #dce3ed; border-radius:12px; padding:16px; margin:14px 0; }}
.case h3 {{ display:flex; align-items:baseline; gap:12px; font-size:17px; margin:0 0 12px; overflow-wrap:anywhere; }}
.status {{ flex:none; padding:3px 9px; border-radius:7px; font-size:15px; background:#eef2f7; color:#475569; }}
.pass {{ color:#086448; background:#e6f7ef; }}
.failure,.error {{ color:#a82033; background:#fff0f1; }}
.reason {{ margin:8px 0 12px; color:#515d70; font-size:15px; }}
.case details {{ border-top:1px solid #e6e9ef; padding:9px 0; margin:0; font-size:14px; }}
.case summary {{ color:#34506f; font-size:15px; }}
.case li {{ margin:6px 0; }} .case ol,.case ul {{ padding-left:24px; }}
.final.frames {{ grid-template-columns:min(100%,310px); }}
.final.frames img {{ height:280px; }}
.evidence, details {{ margin: 8px 0; overflow-wrap: anywhere; }}
.frames {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,210px),1fr)); gap:12px; margin:12px 0; }}
.frames figure {{ background:#f1f5fb; border-radius:10px; margin:0; padding:10px; font-size:14px; overflow-wrap:anywhere; }}
.frames img {{ display:block; width:100%; height:225px; object-fit:contain; margin-bottom:8px; }}
.frames a {{ color:#195788; text-decoration:none; }} .frames a:hover {{ text-decoration:underline; }}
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
<dt>完成时间</dt><dd>{(datetime.fromtimestamp(xml_path.stat().st_mtime).astimezone() if xml_path.exists() else datetime.now().astimezone()).strftime('%Y-%m-%d %H:%M:%S %Z')}</dd>
</dl>
{overview}
{detail}
{raw_link}
</main></body>
</html>
''', encoding='utf-8')

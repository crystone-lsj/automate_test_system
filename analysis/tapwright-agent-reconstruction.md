# Tapwright 执行策略与 Agent-owned Session 重构记录

## 调研范围

本次分析使用了本机的 REA 项目和项目内已经安装的 Tapwright 2.2.0。

- REA 项目 `/Users/mac/REA/rea/`
- Tapwright 源码 `.ios-smoke-tools/ft-tw-poc/lib/python3.12/site-packages/tapwright/`
- 重点文件 `session.py`、`mcp_server.py`、`exploretool.py`、`journey.py`、`scriptrepair.py`、`skill/SKILL.md`

REA 的 JavaScript 静态分析器不能直接反编译 Python wheel。对当前项目 JavaScript 文件执行 `rea analyze` 时，REA 在 macOS 的进程所有权辅助程序编译阶段失败，诊断是 `xcrun` / `DARWIN_USER_CACHE_DIR`，不是 Tapwright 源码语法错误。因此本次没有把 REA 的失败结果误认为 Tapwright 不可分析。Tapwright 本地包已经包含可读 Python 源码，直接按源代码和运行契约分析比对二进制反编译更准确。

## 官方 Tapwright 的执行模型

### 一个 Session 贯穿整条任务

`Session` 同时持有设备连接、WDA session、当前元素列表、键盘状态、焦点字段、前台 App 和最近一次读取结果。MCP 工具直接调用这个 Session。没有脚本 Runner、业务 Control、Agent 恢复器之间的交接。

### 固定闭环

```text
look / snapshot
  -> resolve fresh target
  -> tap / type_text / scroll / back
  -> wait for action result
  -> look again
```

元素引用只属于最近一次观察。页面重绘后返回 `stale`，模型重新观察后再选目标。动作失败与页面不确定被区分处理，输入超时也要求先观察再决定是否重试。

### 原生输入不是普通点击的附属行为

`Session.type_text()` 会验证目标字段、焦点和控件位置，必要时重新点击字段，然后通过 WDA `/wda/keys` 发送字符。`SecureTextField` 是可识别的输入元素，密码字段不被当成普通敏感按钮过滤。

### 业务词不是统一拒绝条件

Tapwright 的普通 Agent 工具可以点击购买、提交、发送、退出等按钮。限制主要用于探索、脚本修复和 Bug 检查的自动搜索，避免这些流程主动遍历破坏性动作。普通任务的权限判断来自用户目标和 Agent 的判断。底层仍保留前台 App、系统遮挡、stale、设备锁、会话所有权和隐私脱敏等保护。

### 探索、回放、报告是同一条链

- `explore` 记录已经读取的页面、成功动作、返回路径和发现
- `record` 保存操作步骤与目标上下文
- `replay` 使用原始目标和页面观察执行，不把模型修复当成默认行为
- `journey` 统计页面、动作、错误、犹豫、错误返回和到达目标的证据
- `scriptrepair` 只对具备稳定目标信息的导航步骤建议修复，输入值和账号引用不会自动修复

## 当前项目的结构性问题

1. `ios-mcp-device.mjs` 的 `nativeElements()` 默认排除 `SecureTextField`。
2. 当前 `input_text` 的原生分支只点击字段，没有通过 `/wda/keys` 发送文本。
3. `agent/sdk-device.mjs` 对 Agent 暴露的是过滤后的 `Control` 风格工具，不是 Tapwright 风格的 Session 工具。
4. `agent/direct-device.mjs` 还要求回到接管前页面，并把 `probe` 结果作为接管完成条件。
5. `agent/action-policy.mjs`、`safeScreen()`、`deviceTools()`、`directDevice()` 叠加了业务词拦截和多次状态拒绝。
6. 脚本、Agent、宿主复核各自维护一部分状态，Agent 无法持续拥有整条用例。

这些问题解释了为什么登录脚本能输入账号，却长期无法输入密码，也解释了为什么 H5 业务弹窗只能在有限动作集合里被处理。

## 本次新增的实现

### Tapwright 风格设备面

新增 `agent/tapwright-device.mjs`，提供以下工具

`look`、`tap`、`type_text`、`scroll`、`back`、`open_app`、`get_webviews`、`switch_context`、`wait_for`、`verify`、`screenshot`

这个面向 Agent 的 Session 具有以下行为

- 一个设备会话对象贯穿整条用例
- 每次动作使用最近一次观察的 ref
- 动作后清除旧观察，要求重新 `look`
- 原生和 H5 使用同一工具契约
- 不按业务词拒绝普通 Agent 动作
- SecureTextField、TextField、TextView 都作为输入目标
- 原生输入通过 WDA `/wda/keys` 发送
- 宿主仍保留设备会话、前台 App、WDA 新鲜度和最终验证职责

### Agent-owned 完整用例入口

新增 `agent/autonomous-case.mjs` 的 `runAutonomousCase()`。它把整条用例说明、需求约束和用例实现参考一次性给 Agent。Agent 获得独占 Session 后，直到完成或无法判定前持续操作设备。结果只有在宿主 `verify` 返回真时才算通过。

### CLI 接入方式

- `IOS_AGENT_CASE=1` 启用 Tapwright 风格工具面
- 或设置 `IOS_CODEX_MODE=agent-owned`
- 这条路径不经过 `directHandoff()`，也不要求恢复到脚本原页面
- 旧的 `legacy` Agent 恢复链保持不变，便于做 A/B 对比

## 还没有做的事情

当前变更已经把新执行链和现有 Runner 分开，但还没有在真机上完成一次完整业务用例验收。原因是本轮没有启动或占用用户的真机，也没有把所有用例都强制迁移到 Agent-owned 模式。下一步应先用登录和一个 H5 业务弹窗用例验证以下四点

1. SecureTextField 能被 `look` 返回并成功输入
2. 业务弹窗可以由 Agent 直接处理
3. 原生和 H5 context 切换后仍由同一个 Session 操作
4. `verify` 失败时结果为失败或未确认，不允许 Agent 自行宣布通过


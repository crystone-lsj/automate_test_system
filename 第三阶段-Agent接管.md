# 第三阶段：Agent 接管

第三阶段把脚本执行和 Agent 探索放进同一条可审计的运行状态机中。设备操作仍然只走官方 Tapwright MCP。

## 状态

脚本运行中，`running`

脚本遇到断言失败，生成脱敏上下文并保留 Tapwright daemon，`handoff_required`

Codex 获得设备租约，创建新的 Agent 会话，`agent_owned`

Agent 通过官方 Tapwright MCP 完成探索并提交结构化结果

宿主重新 `look`，核对用例的最终业务断言

最终结果，`PASS`、`FAIL`、`BLOCKED`、`UNKNOWN`

## 新增 MCP 工具

`get_handoff` 读取失败步骤、最后一次动作、最后响应、近期事件和下一目标。

`takeover_run` 转移设备独占租约并创建 Agent 会话。返回的 `agent_session.prompt` 是给 Codex Agent 的执行上下文。

Codex 必须使用名为 `tapwright` 的官方 MCP。接管会话禁止调用 `ios_test`、Appium 或其他旧设备工具。若 `tapwright` MCP 未连接，接管应标记为 `BLOCKED`，不能用旧链路代替。

`submit_agent_result` 接收 Agent JSON。宿主不会直接相信 Agent 的 PASS，而是使用同一官方 Tapwright Session 再次 `look` 并核对 `final_expect_text`。

`release_run` 释放设备。没有结果时运行记为 `UNKNOWN`。

## Agent 结果格式

```json
{
  "outcome": "PASS",
  "protocol": "official-tapwright-mcp",
  "confidence": "confirmed",
  "summary": "已在选课单内识别目标课程",
  "observed_goal": "选课单 科学思维 合计",
  "actions": [{"tool": "tap", "target": "选课单"}],
  "evidence": [{"kind": "look", "text": "选课单 科学思维 合计"}],
  "blocked_reason": null
}
```

Agent 只有在 `protocol` 明确为 `official-tapwright-mcp` 时才有资格提交 PASS。缺少该字段会被宿主标记为 `BLOCKED`。

## 判定规则

Agent 返回 `PASS` 且宿主观察到全部最终断言，才是 `PASS`。

Agent 返回 `PASS`，但宿主观察到预期文本缺失，是 `FAIL`。

设备不可访问或宿主无法建立观察，是 `BLOCKED`。

结果缺失、JSON 非法或证据不足，是 `UNKNOWN`。

## 当前边界

本阶段创建了可持久化的 Agent 会话契约和官方 Tapwright MCP 执行上下文。Codex 桌面负责依据 `agent_session.prompt` 启动实际 Agent 回合，并在结束时调用 `submit_agent_result`。编排器不会调用项目自定义 `Control`、`agent/tapwright-device.mjs` 或旧 Appium 链路。

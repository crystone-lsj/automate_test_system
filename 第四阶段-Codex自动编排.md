# 第四阶段：Codex 自动编排

第四阶段提供高层 `run_case` MCP。Codex 只需要调用一次，编排器会完成整条用例生命周期。

对于一个需求目录，使用 `run_suite`。它会按目录内 JSON 文件名顺序逐条调用 `run_case`，并返回整套汇总结果。

## 自动流程

```text
run_case(case_id)
  → start_run
  → wait_run
  → 脚本 PASS，直接输出报告
  → handoff_required，自动 get_handoff
  → takeover_run
  → 启动新的 Codex Agent
  → Agent 只使用官方 tapwright MCP
  → submit_agent_result
  → 宿主重新 look 和断言
  → 输出 PASS / FAIL / BLOCKED / UNKNOWN 报告
```

## MCP 工具

```text
run_case
```

```text
run_suite({"suite": "家长端购课需求"})
```

参数：

```json
{
  "case_id": "course-cart-add",
  "timeout_seconds": 1800,
  "agent_timeout_seconds": 900,
  "reuse_daemon": false
}
```

`run_case` 默认使用 `CodexCliAgentDriver`。它通过 `codex exec` 创建新的 Agent 进程，使用已注册的官方 `tapwright` MCP，并在子会话配置中禁用 `ios_test` 和 `test_orchestrator`，避免回退和递归调用。

## 结果

返回内容包含：

- `run`
- `handoff`
- `takeover`
- `agent_result`
- `host_assertion`
- `report`

Agent 没有返回结构化结果、Codex 无法启动或官方 Tapwright MCP 不可用时，结果会记为 `BLOCKED` 或 `UNKNOWN`，不会伪造 PASS。

## 离线测试

使用注入的 Fake Agent Driver 验证自动编排，不需要真机和模型网关。真实运行时使用默认的 Codex CLI Driver。

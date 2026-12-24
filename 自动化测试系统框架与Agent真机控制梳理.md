# 当前自动化测试系统架构

当前系统已经切换为官方 Tapwright 执行链路。

```text
声明式 JSON 用例
  ↓
Python runner
  ↓
官方 Tapwright CLI / 官方 Tapwright MCP
  ↓
iPhone / iPad 真机
```

## 组件职责

### runner

负责加载 JSON 用例、执行步骤、保存页面响应、生成接管上下文、管理设备租约、接收 Agent 结果、执行宿主断言、保存路径和生成报告。

### device/tapwright_mcp.py

这是官方 Tapwright 的薄调用层。它只负责启动官方 daemon、转发官方工具调用和结束 daemon，不转换控件、不维护项目自定义元素对象。

### test_orchestrator_mcp.py

向 Codex 提供 `list_cases`、`start_run`、`run_case`、`get_run_status`、`wait_run`、`get_handoff`、`takeover_run`、`verify_run`、`get_report`、路径回放和运行管理工具。

### Codex Agent

接管时通过 Codex CLI 建立新的 Agent 会话。Agent 只使用已注册的官方 `tapwright` MCP。宿主在 Agent 结束后重新 `look`，独立确认最终结果。

## 关键原则

- 用例输入是 JSON，不加载旧 JavaScript 页面对象。
- 设备操作只经过官方 Tapwright。
- 一个运行只能有一个设备控制者。
- Agent 的 PASS 不能替代宿主最终断言。
- 候选路径必须经过新进程严格回放，回放通过后才能晋升正式路径。
- 设备连接失败、结果未知或证据不足时记录 BLOCKED 或 UNKNOWN。

## 主要目录

```text
runner/                         Python 编排器
device/tapwright_mcp.py        官方 Tapwright 调用层
test_orchestrator_mcp.py       Codex MCP 服务
学什么测试用例仓库/flows/       声明式 JSON 用例
reports/orchestrator/           运行状态、事件、证据和路径
```

旧 Node 运行器、旧设备适配器和旧 Agent 控制模块已从当前执行链路移除。

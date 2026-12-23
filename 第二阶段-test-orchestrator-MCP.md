# 第二阶段 `test_orchestrator` MCP

Codex 通过本地 stdio MCP 服务调用测试系统，不再需要直接执行复杂 shell 命令。

## 已提供工具

| 工具 | 用途 |
| --- | --- |
| `list_cases` | 列出声明式测试用例 |
| `start_run` | 后台启动一条用例并返回 `run_id` |
| `health_check` | 检查 Tapwright 和测试环境 |
| `get_run_status` | 读取当前步骤和运行状态 |
| `list_runs` | 查询历史运行记录 |
| `validate_case` | 启动前校验用例结构 |
| `wait_run` | 等待运行结束或超时 |
| `cancel_run` | 请求停止正在执行的运行 |
| `get_run_events` | 增量读取运行事件 |
| `get_handoff` | 读取运行器产生的 Agent 接管上下文 |
| `takeover_run` | 请求接管已有 handoff 的运行 |
| `verify_run` | 进行宿主侧最终结果核验 |
| `get_report` | 读取状态、事件和证据文件清单 |

## Codex 调用顺序

```text
health_check
  → list_cases
  → validate_case(case_id)
  → start_run(case_id)
  → wait_run(run_id)
  → verify_run(run_id)
  → get_report(run_id)
```

运行中可以使用 `get_run_status` 和 `get_run_events` 查询进度，需要终止时使用 `cancel_run`。

运行中可以使用 `get_run_status` 查询进度。第二阶段已经建立
`get_handoff` 和 `takeover_run` 的协议接口，但第一阶段运行器还不会自动暂停并生成 handoff。
真正的脚本暂停、Agent 接管和原会话恢复属于下一阶段。

## 本地注册

当前机器已经注册为全局 Codex MCP：

```toml
[mcp_servers.test_orchestrator]
command = "/usr/bin/python3"
args = ["/Users/mac/Documents/ChatGPT/自动化测试方案研究/test_orchestrator_mcp.py"]
```


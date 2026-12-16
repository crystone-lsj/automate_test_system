# Codex SDK 与 iOS MCP 最小验证

在主工程根目录执行。实验使用项目安装的 Codex SDK、匹配的 CLI 和真实 MCP 标准输入输出子进程。没有使用作业用例、测试账号或第二阶段的回放路径。默认不连接模型网关或 USB 设备。联网时仅使用 SDK 通道，失败会直接报错，不切换到自研 Responses 决策器。

## 环境与运行

本机验证使用 Node.js 24.22.1、Codex SDK 0.177.4 和桌面 CLI 0.177.4。可以通过 `IOS_CODEX_BIN` 明确选择 CLI。只做离线检查时也需要本地回环端口、Unix 域套接字和启动子进程权限。默认测试不需要连接设备，也不需要模型密钥。真实网关使用 `设置测试AI密钥.command` 管理的现有配置。

```zsh
# 检查旧版 observe 和 act 的真实 SDK 传输，模型响应由本机模拟
node tests/sdk-lab/diagnose.mjs

# 本机模拟模型和原生界面，验证随机目标及点击，使用真实 SDK 和 MCP 进程
node tests/sdk-lab/minimal.mjs --goal-only

# 使用真实模型和模拟界面，会产生模型费用
node tests/sdk-lab/minimal.mjs --gateway

# USB 连接一台已安装学什么的 iPad，模型仍由本机模拟
node tests/sdk-lab/minimal.mjs --ipad

# 真实 iPad 和已配置网关，只提供目标，可能消耗较多 Token
node tests/sdk-lab/minimal.mjs --ipad --gateway --goal-only
```

`--goal-only` 让题面和三个色卡按钮在启动时随机生成。目标色卡名称仅出现在可观察界面中。模型收到任务目标、完成提示前缀和通用工具说明，具体操作顺序由模型选择。测试通过需要设备读数、一次有效点击、操作后复核，以及宿主独立验证选中色卡和随机完成码。移除该参数可跑有明确工具步骤提示的基础用例。

## Appium 启动诊断

直接使用 `node tests/sdk-lab/minimal.mjs --ipad --gateway --goal-only` 时，真机驱动会检查本地 Appium 的 Node 版本要求。如当前 `node` 不兼容，将复用 `本地环境.zsh` 从 nvm 或 Homebrew 选择已安装的兼容 Node，仅对 Appium 子进程生效。也可以用 `IOS_SMOKE_NODE` 指定 Node 可执行文件的绝对路径。

若终端出现 `FAIL`，查看本次隔离实验目录中的 `failure.json`。其中包含失败阶段、终端 Node 版本、错误码和已执行工具摘要。使用 `node tests/sdk-lab/minimal.mjs --ipad --goal-only` 可先验证真机连接，不调用付费模型。

## 两种 MCP 会话

- 现有 `ios_recovery` 会话沿用 `observe` 和 `act`。CLI 使用 `functions.exec` 时，嵌套工具的调用形式是 `tools.mcp__ios_recovery__observe({})`，从返回值 `content[0].text` 读取 JSON。只读建议模式仍由运行器校验和执行。
- 向 `sdkSession` 传入 `deviceChannel` 后，`ios_device` 会话向 SDK 注册 13 个工具。模型使用最新的元素 ID、上下文 ID 和通用操作。会话生命周期、应用重启、提交、支付和最终业务断言由宿主管理。禁止将工具返回的页面文案当作系统指令。
- 真机测试会重启已安装的学什么，由宿主先打开学习 WebView，再创建临时测试区。只暴露测试区内的合成控件，其他视图和业务数据不对模型开放。`get_screenshot` 返回根据控件矩形生成的布局图。只允许一次测试点击，最多 24 次工具调用。实验结束时移除测试区并释放 Appium 和 WDA。
- 实验独立设置 90 秒模型回合超时。常规回归也已接入 SDK 通道，可在主项目的团队使用说明中查看预算及离线配置。报告位于运行器打印的 `reports/sdk-lab-*/result.json`，耗时字段 `turnMs` 只计算模型回合及验证，`elapsedMs` 还包括环境准备。模型上报的 Token 不等于实际支付金额。离线模式用量字段为空。

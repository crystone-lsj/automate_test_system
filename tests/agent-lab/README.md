# 5.1 / 5.2 独立真机实验

在主仓库根目录使用已安装的 Node、Codex SDK、Appium、Xcode、Vision 和本地 OpenCV 环境。需要一台已登录的 USB iPad、空闲的真机会话和项目网关配置。实验使用同一模型线程逐轮观察。截屏和可见控件经本地处理后发往测试网关，建议使用专用测试账号。脱敏规则不能保证识别全部个人信息。

```sh
node --test tests/agent-lab/controls.test.mjs
node tests/agent-lab/experiment.mjs
node tests/agent-lab/visual-only.mjs
node tests/agent-lab/experiment.mjs agent-visual-XXXXXX
node tests/agent-lab/report.mjs agent-visual-XXXXXX visual-only-YYYYYY agent-visual-ZZZZZZ
```

将编号替换为对应的首次、纯视觉、复用实验目录名。报告输出到复用目录的 index.html，展示决策前画面并引用其他两次运行的文件。保留三个目录的相对位置。result.json 中 events 的 usage 是每轮 SDK 快照，不作为可相加的计费凭据。

- 首轮不加载任何用例或已录制步骤。Agent 读取截图和当前可操作控件，通过 MCP observe 和 act 提出本轮动作。宿主复核页面版本、目标和权限，并通过 WDA 或 WebView 执行。每轮重新观察。最终判定来自宿主检查。
- 目标包含进入购物车、选择付费课程、结算、查看支付渠道和勾选本单协议。实验可能改变选课单勾选状态和本单协议状态，空选课单允许一次加购。未验证空购物车场景。仅在测试应用前台运行，不允许提交订单、实际付款、改地址、登录或删除。
- 复用时只有同一界面类型下仍合法、唯一匹配的历史控件才成为建议。控件指纹受位置和文字变化影响。Agent 可以选择其他动作，历史记录不能提高权限。
- 视觉专项在临时 H5 区域生成九个圆形。随机选择一个橙色位置，三轮不重复。除截图外不向模型提供题目位置、控件、DOM 或 OCR。宿主把模型给出的坐标映射到测试区内的按钮并点击，读取实际选中索引，结束时移除测试区。
- 业务截图在本地经 OCR 和人脸遮挡，纯视觉专项仅拍摄临时测试画面。任务无固定 Token 上限，单次 SDK 超时和重复无进展保护仍然生效。

# M1 · iOS 设备与 H5 验证

运行器根目录的 `platforms/ios` 是 M1 验证入口。使用 Python 3.12、Tapwright 2.2.0、pymobiledevice3 11.80.0；测试对象是学什么。此入口没有模型和回放引擎，尚未接管原终端。设备动作只经 Tapwright 的 WDA Runner，Web Inspector 只读。

## 环境和签名

在已初始化 Xcode 的 Mac 打开开发者模式、完成设备信任，测试构建允许 WKWebView 检查。设备开启 Web 检查器。先退出其他占用同一设备的测试工具。

```sh
python3.12 -m venv .ios-smoke-tools/m1-env
source .ios-smoke-tools/m1-env/bin/activate
python -m pip install -r platforms/ios/requirements.lock
python -m pip check
```

在本机设置 `IOS_SMOKE_XCODE_TEAM_ID`，按需设置 `IOS_SMOKE_WDA_BUNDLE_ID`（不含 .xctrunner）。签名证书和描述文件由本机 Xcode 提供。首次构建从 npm 官方仓库取独立 WebDriverAgent 17.2.1 源码，核对 SHA-512 后编译，仅使用其中的 Xcode 工程，无需安装 Appium 或 Node。日志位于 `.ios-smoke-tools/m1/build.log`。

```sh
python -m platforms.ios.provision --build-wda
python -m platforms.ios.provision --install-wda --device iPhone
python -m platforms.ios.provision --ipa "/本机路径/学什么.ipa" --device iPhone
```

`--build-wda` 只构建并校验签名；`--install-wda` 构建后安装；`--ipa` 安装指定学什么真机包。已装正确版本时直接使用，预检检查 Bundle ID、构建号和 WDA 是否存在。设备用 `--device iPhone` 或 `--device iPad` 选择；同类型必须只有一台已配对的 USB 真机。设备锁按物理设备隔离。

## 执行

在仓库根目录运行，替换实际构建号。首次启动可显式加 `--launch`。业务场景从已登录且解锁的选课首页开始。测试中不要操作手机。

```sh
python -m platforms.ios inventory --device iPad
python -m platforms.ios inspect --launch --build 20261214134552
python -m platforms.ios roundtrip --build 20261214134552
python -m platforms.ios h5-roundtrip --build 20261214134552
python -m platforms.ios scroll --build 20261214134552
python -m platforms.ios service --build 20261214134552
python -m platforms.ios reconnect --build 20261214134552
python -S -m unittest discover -s tests/contract -v
```

- `inspect`：读取当前前台、页面、视口、缩放和控件数。前台不是学什么时拒绝读取控件及截图。
- `roundtrip`：原生「选课 → 我的 → 选课」，核对我的订单和截图尺寸。此项没有 H5 证据。
- `courses`：从首页学科分组进入美育，或在美育列表直接读取可见卡片、同名情况、选中模式。
- `h5-roundtrip`：在真实列表向 WebKit 发送 Runtime.evaluate，暂停客户端接收响应，触发超时并释放页面连接。用 WDA 切换模式再切回，每次由新的 DOM 核对，最终停在列表。

- `scroll`：在美育列表的卡片区域内上下滚动，用首卡纵坐标变化验证方向，重新采集可操作的标题，最后退回首页。裁切或被遮挡的目标不能获得点击坐标。
- `service`：从美育列表可见卡片中寻找「诊断后报名」等入口，进入诊断弹窗内客服。核对独立标题与底部输入框，识别左箭头后由 WDA 返回，核对前后课程全名、完整班号与弹窗消失，再回首页。当前只验证可见候选，未实现 YAML 的跨页搜索和换模式策略。若单独从已打开的客服页运行 `service-return`，没有进入前的班号基线，不能证明返回同一班级。
- `web`：读取当前页面的 DOM，无法读取时退出码 2。`service_navigation=passed` 只表示导航及原班级复核通过，不能覆盖 `service_dom=blocked`。外层页面、可见 frame、内部 DOM 分别留证。
- `order`：预先停在确认订单页，读取课程明细、应付金额和各支付方式的可用状态。只检查字段能否读取，未与上游订单数据对账。缺失或加载中即阻塞。
- `reconnect`：重建 WDA，验证旧操作凭证失效。发送结果未知会冻结后续动作，重连不解冻。

## 操作与观察的边界

1. 每次动作都绑定当前设备、会话代次、控制者和页面快照。发送前重新读原生树及前台；发出后消耗快照。单级返回允许短暂转场，只复读，不重发。
2. Web Inspector 在独立子进程运行，固定只读脚本。只接纳唯一、可见、已加载且与原生页面一致的文档。默认 25 秒上限，连接重建可能耗时约 10 秒。进程超时即回收，页面或控制权已变化时丢弃结果。
3. 仅在已测量的全屏 WebView 里换算 CSS 坐标，检查缩放、视口、安全区域和 DOM 命中。客服按标题行识别唯一朝左箭头，点击前二次核对。没有硬编码返回坐标。

## 真机验收记录

两端均为学什么 `com.student.learnwhat`，构建 `20261214134552`，使用已装的 WDA。以下结果来自本次 M1 分项运行，不能视为原 34 条用例的回归结果。

| 项目 | iPhone | iPad |
| --- | --- | --- |
| 竖屏视口 / 截图像素 | 414×896 / 828×1792 | 834×1112 / 1668×2224 |
| 原生选课 → 我的 → 选课 | 通过，读到我的订单 | 通过，读到我的订单 |
| 美育列表 DOM | 4 张可见有名卡片，存在同名 | 3 张可见有名卡片，存在同名 |
| DOM 故障注入后 WDA 切换 | 线下面授 → 在线网课 → 线下面授，代次 1 | 同左，代次 1 |
| H5 列表上下滚动 | 待验 | 通过；首卡 Y 变化 -290、+309 CSS 像素，均重新取到 3 个候选 |
| 从诊断弹窗进入客服并原路返回 | 通过，课程全名和班号一致，弹窗消失，回到首页 | 完整复测通过，班号来源为详情，返回同班且弹窗消失，回到首页 |
| 客服页面 Web Inspector | 阻塞，未获得可检查的前台客服文档 | 相同阻塞 |
| 确认订单只读 | 待验 | 1 条课程明细，¥242.00，支付宝支付可用。未提交或支付 |
| WDA 重连 | 代次 1 → 2，拒绝旧凭证，仍在选课页 | 代次 1 → 2，拒绝旧凭证，仍在确认订单页 |

验收过程中的修正：

- iPad 悬浮标签和课程卡片边缘相交。Tapwright 的遮挡列表包含边缘相交，原来会误拒两个标签。现在只对标签核查实际点击中心；课程列表滚动后，授课模式文字可提供页面线索，但被挡住的开关仍不可点击。确认订单只读标题也与可点击性分开，必须再由 DOM 核对页面。
- iPad 首次客服返回未成功，复核仍在客服页；单独返回成功。加入转场只读等待后，从首页重跑完整链路通过。没有证据将首次失败归因于转场，单次成功也不能证明稳定性。禁止自动重复发送返回。

### 客服页复测：iPad 重新安装构建号 1

WDA 的可访问性树能读到独立客服标题和底部输入框，视觉定位可以找到返回箭头。它们能证明导航状态，无法证明内部 frame 的加载情况。iPhone 调试时 Web Inspector 只列出原班级详情，向该文档查询会超时。当前在客服页排除标题明确为详情的后台候选，若无可检查的前台文档则报告阻塞。DOM 失败不占用 WDA 操作队列。

本用例的诊断弹窗调用 `hbdGSStudy.toPushPage`，经 `toPushH5Page:` 进入 `GSTeacherInfoWebController`，由基类 `GSWebViewController` 创建 WKWebView。与 `OnlineServiceAction` 是不同入口。在该基类开启 inspectable 后，重装的 iPad 构建运行 `python -m platforms.ios service --device iPad --build 1`，结果如下（上表仍为旧包数据）：

- 首轮客服页读取期间控件树发生变化，快照过期，DOM 记录为 blocked。WDA 重新确认标题、输入框和视觉箭头，返回同一班级，弹窗消失，回到首页。
- 第二轮首次读取也过期。用新快照重读一次，Web Inspector 确认客服根节点、标题、返回按钮及一个可见且设置了 src 的 iframe。内部文档为 `inner_unavailable`，无法通过外层脚本检查聊天输入框或内容。导航再次通过。新包尚未在 iPhone 复测。
- 只有快照过期时重读一次，无重复点击。缺失、超时或再次过期时继续单独记录 DOM 阻塞，并按原规则核实 WDA 与视觉证据后返回；页面错误或候选不唯一时停止。DOM 成功时也使用同一 WDA 返回路径。

### 验收边界

- 本机完成依赖检查、独立 WDA 源码校验与签名构建、签名验证以及测试 IPA 元数据检查。两台设备已有正确构建，本次未覆盖安装。仍需在干净 Mac 验证从零安装、签名部署、启动。
- 标准库离线契约测试 23/23 通过，另通过 `node --check platforms/ios/observe.js`。包含客服 DOM 重读与阻塞、控制权切换、迟到结果、同页多文档、坐标错误、遮挡和未知回执。需要补真机旋转及缩放、同域多窗口、输入和 WDA 在发送中断连的专项；重连成功不等同于验证发送中断。
- 订单页本次仅验证可读性。课程列表存在同名，候选按当前画面内的卡片和标题定位；iPad 列表未直接提供班号，进入详情后才确定班号。指定班级的完整身份匹配与断言须在业务运行器中核对。
- 主入口：[专项 CLI](../platforms/ios/__main__.py)；[iOS 适配器](../platforms/ios/adapter.py)；[只读观察器](../platforms/ios/web.py)；[离线测试](../tests/contract/test_ios.py)。

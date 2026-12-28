# FusionTest + Tapwright 真机小验证

第一轮验证学什么的原生底栏。首次动作由脚本指定，Tapwright 读取控件并点击，FusionTest 的 record_action 和 FileTraceStore 保存控件类型与标签。回放由 FusionTestRunner.run 执行，回放不匹配即失败，禁止调用模型修复。脚本限制为先点「我的」、再点「选课」，无业务写入。

## 运行

从工程根目录执行。使用本机已准备的 Python 3.12 虚拟环境。换电脑时可用 Python 3.12 创建相同路径的 venv，再用该环境的 Python 执行 `python -m pip install fusiontest==0.2.79 "tapwright[ocr]==2.2.0"`。

1. 退出原测试菜单，关闭其他设备控制程序。只连接一台已解锁、已信任 Mac 的 USB iPhone。
2. 手机上需已安装学什么和有效签名的 com.student.learnwhat.wda.xctrunner。使用已登录、选课首页可见「美育」和「科学思维」的账号，停在选课首页。
3. 首次执行录制和回放：

```sh
.ios-smoke-tools/ft-tw-poc/bin/python verification/ft-tw-poc.py both
```

4. 后续只复用磁盘记录：

```sh
.ios-smoke-tools/ft-tw-poc/bin/python verification/ft-tw-poc.py replay
```

改用 `inspect` 可启动连接并仅打印固定标签的识别结果。Tapwright 独立启动已有 WDA，运行时避免手动操作手机。

## 如何判定

- 「我的」标签选中并显示「我的订单」，随后「选课」标签选中且首页「美育」「科学思维」可见。
- 终端退出码为 0，结果为 `replayed`、两步。计时只包括 FusionTest 回放步骤，不包括启动 WDA。
- `reports/ft-tw-poc/traces/` 存放路径，`reports/ft-tw-poc/result.json` 是最后成功的回放；失败时以本次退出码和终端输出为准。
- 该验证不覆盖自然语言自主探索、H5 DOM、视觉定位、故障恢复或用例生成。下一关建议使用「美育 → 诊断弹窗 → 客服 → 原班级」并独立核对入口、课程名、班级编号和弹窗状态。

## 第二轮：美育首课探索与跨进程回放

沿用上面的真机环境，先停在选课首页。探索需要本项目已有的测试模型配置及 Node；回放不需要联网调用模型。在工程根目录分别执行：

```sh
.ios-smoke-tools/ft-tw-poc/bin/python verification/ft-tw-explore.py explore
```

```sh
.ios-smoke-tools/ft-tw-poc/bin/python verification/ft-tw-explore.py replay
```

每次在 `reports/ft-tw-explore/<运行时间>/result.json` 记录页面、操作、模型用量和结果。成功探索会更新同一目标在 `traces/` 下的记录；失败后勿把旧路径当作本轮产物。仅在上轮遗留于课程列表或详情页时可用 `explore --reset`，准备动作单列为 setup。

模型基于实际可见标签和未完成的子目标逐步选择导航动作；页面识别、候选过滤、左上角深色箭头检测及首课名称核对由本项目适配器负责。验证范围是当前页面版式及可识别的课程命名格式。未连接 H5 DOM，未验证同名课程的唯一班级编号。回放会重新识别控件与箭头；以 passed 为真、engine 为 replayed、calls 为 0 作为无模型回放通过的条件。

## 第三轮：SCIENCE-DIAGNOSIS-SERVICE（2026-12-21）

在同一环境，选课首页开始。使用 PyYAML 读取 [业务检查点](ft-tw-service.yaml)。分别在两个进程执行：

```sh
.ios-smoke-tools/ft-tw-poc/bin/python verification/ft-tw-service.py explore
.ios-smoke-tools/ft-tw-poc/bin/python verification/ft-tw-service.py replay
```

| 运行 | FusionTest 用时 | 模型调用 | tokens | 结果 |
| --- | ---: | ---: | ---: | --- |
| [探索](../reports/ft-tw-service/20261221-111215-149158/result.json) | 50.49 秒 | 7 | 2485 | 通过 |
| [跨进程回放](../reports/ft-tw-service/20261221-111339-725722/result.json) | 31.89 秒 | 0 | 0 | 通过 |

计时不含连接 WDA 和准备操作。首次探索从前期探测留下的详情页用 explore --reset 复位，两次准备点击单列为 setup。[磁盘轨迹](../reports/ft-tw-service/traces/08cd4da8ade1d83e848756af19542616.json)只存正式路径的七次点击。同目标的下次成功探索可更新轨迹。回放禁止复位和模型兜底。

1. 前四步用 WDA 可访问性控件，依次点首页上方美育、首门寒假C+、诊断后报名、诊断弹窗内的在线客服。页面上另有底部客服，不能替代。
2. 弹窗内是按钮，客服独立页面是顶栏标题，另需底部输入框出现，禁止输入。预探测发现标题先于输入框出现。此处检查用户可见状态，没有检查七鱼 iframe 的 src。
3. 后三步均从当前截图重新识别左上角箭头。首次返回即复核课程全名、完整班号相同且诊断弹窗特征已消失，后两步复位首页。报告只留班号摘要；模型只收到受限动作和页面概况。

[旧报告](../reports/20261218-174714.nGkeC6/index.html)记录 get_webviews 未完成、设备已归还或现场不确定，后续返回被拒。本次完全绕开 Appium 的 WebView 枚举。验证的是同一业务分支的独立实现，不包含旧运行器故障后的接管与归还。只覆盖本机当前样式、线下一年级首门有诊断的课程和当前班号格式，未覆盖换班序、切换授课模式或搜索其他可诊断课程。

### 框架取舍

- [ai-mobile-tester 官方仓库](https://github.com/techbyfloig/ai-mobile-tester)：借鉴 YAML 离线校验、原生和 WebView 各自的定位器及无模型执行。其 iOS 目标是模拟器，原生定位修复不能直接视为 H5 修复。当前 YAML 是本项目的检查点格式，具体匹配和断言仍由 Python 实现。
- [SimDrive 官方文档](https://docs.simdrive.dev/)：借鉴截图标记候选区域并重新定位的思路。本次只用了本地箭头几何检测，未接入 SimDrive。视觉负责找到操作位置，业务证据负责判断是否通过。
- 后续优先隔离 DOM 读取超时与设备操作权，保留操作结果不明时的重新观察。控件失效时只生成候选定位，原业务断言及独立回放均通过后采纳。业务覆盖从需求列出分支和缺口，不能只从已成功路径反推。

## 第四轮：客服弹窗定位失效、接管及独立回放（2026-12-21）

运行 [定位修复验证程序](ft-tw-repair.py)。沿用第三轮的设备、模型配置与选课首页起点。第一条命令打印运行目录，第二条使用该目录末尾的时间编号替换 RUN_ID。

```sh
.ios-smoke-tools/ft-tw-poc/bin/python -u verification/ft-tw-repair.py
.ios-smoke-tools/ft-tw-poc/bin/python -u verification/ft-tw-repair.py --replay RUN_ID
```

1. 复制第三轮轨迹到本轮 broken 目录，将第 4 步「在线客服」改为「进入客服」。真机界面与 YAML 检查点均使用原版。
2. [修复记录](../reports/ft-tw-repair/20261221-112319-161918/repair.json)：脚本完成 1–3 步，FusionTest 的 resolve_action 两次无法匹配旧标签。自研接管逻辑把检查点、已执行动作、失效标签及当前候选交给模型。模型在「在线客服」「放弃诊断」中选中前者，设备点击后确认独立客服标题及输入框，归还脚本执行 5–7 步。7 步 WDA 会话指纹一致。耗时 29.70 秒，1 次调用、371 tokens。
3. 仅在全部检查通过后写入 candidate。与 broken 相比只有第 4 步标签改变。[独立回放](../reports/ft-tw-repair/20261221-112319-161918/replay.json)校验候选文件摘要后使用 FusionTest ReplayOnly，在新进程、新 WDA 会话完成 7 步，耗时 31.87 秒，0 次模型调用。两次均核对课程全名、完整班号、弹窗消失，并回到选课首页。
4. [验证后路径](../reports/ft-tw-repair/20261221-112319-161918/verified/08cd4da8ade1d83e848756af19542616.json)独立保存。原始轨迹摘要未变。计时不含 WDA 启动。

本轮只验证已识别页面内、已有候选控件的一处标签失效。候选由第三轮适配器提供，仍要求弹窗按钮符合预设的两类客服文案。本实验只允许修复一处；未测试陌生新文案、页面结构改变、多步绕行、设备失联或旧运行器接管。

## 第五轮：页面不符时连续接管两步（2026-12-21）

沿用第三轮的真机与选课首页起点。第二条命令中的 RUN_ID 使用第一条命令输出的目录名。

```sh
.ios-smoke-tools/ft-tw-poc/bin/python -u verification/ft-tw-repair.py --gap
.ios-smoke-tools/ft-tw-poc/bin/python -u verification/ft-tw-repair.py --replay RUN_ID
```

- [故障脚本](../reports/ft-tw-repair/20261221-112825-835757/script.json)：在副本中移除第 3、4 步，保留第 5 步的前提「客服就绪」。详情页上也有左上角箭头，定位能成功，但页面不符，脚本暂停点击。
- [接管记录](../reports/ft-tw-repair/20261221-112825-835757/repair.json)：模型收到业务目标、剩余脚本、已执行动作与现场候选。第一次选「诊断后报名」，到达弹窗时目标未满足，继续观察并选「在线客服」。确认独立标题和输入框、再次读取通过后才归还。脚本从第 5 步继续，同一 WDA 会话完成 7 步。32.07 秒、2 次调用、724 tokens。
- [独立回放](../reports/ft-tw-repair/20261221-112825-835757/replay.json)：新进程、新 WDA 会话，用同一份候选路径完成 7 步，30.94 秒、0 次模型调用。两次均核对原课程全名、完整班号和弹窗消失，并复位选课首页。计时不含 WDA 启动。[已验证轨迹](../reports/ft-tw-repair/20261221-112825-835757/verified/08cd4da8ade1d83e848756af19542616.json)比故障副本只多两次点击。

这是受业务检查点约束的连续恢复。页面识别和合法候选由适配器提供，原 YAML 仍按顺序复核。实验没有验证未知页面自由探索、设备断连恢复或正式运行器的异常接管。

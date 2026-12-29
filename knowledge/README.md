# 第一阶段：飞书 PRD 读取器

这个模块从飞书 `产研知识库` 读取 PRD，正文保存在当前项目的本地缓存中。它是第五阶段的第一步，暂时不接 VikingDB，也不上传源码。

## 读取 324 家长端 PRD

```bash
python3 -m knowledge \
  --path '业务产品部/产品文档/400_高思运营/324_家长端' \
  --keywords '购课,选课单' \
  --limit 10 \
  --pretty
```

飞书实际目录包含 `450_PRD`，命令中的路径可以省略这一层，读取器会自动补全。

## 扩大到整个产研知识库

全库模式使用飞书搜索接口，因此必须给关键词，避免无界遍历：

```bash
python3 -m knowledge \
  --path '' \
  --keywords '家长端,课程购买' \
  --limit 10 \
  --pretty
```

每个关键词会最多检查 3 页搜索结果，然后按文档标题去重并读取正文。

## 本地缓存

默认缓存目录为：

```text
knowledge_cache/prd/
```

每篇文档一个 JSON 文件，另外生成 `last-read.json`。重复读取时优先使用缓存。需要重新读取正文时加：

```bash
python3 -m knowledge --refresh
```

## 当前边界

- 只读飞书文档
- 只读取 `docx` / `doc`
- 不修改飞书内容
- 不建立向量库
- 不分析 Git 变更
- 不自动生成正式测试用例

后续阶段会把这里的 JSON 结果传给候选用例生成器。

## 第二阶段：读取本地 Git 变更和源码

第二阶段读取开发分支相对 `main` 或 `master` 的提交记录、变更文件和源码正文。源码按指定提交从本地 Git 对象读取，忽略工作区未提交内容，不上传到飞书或其他远程服务。

```bash
python3 -m knowledge changes \
  --repo . \
  --base main \
  --pretty \
  --output /tmp/git-changes.json
```

不指定 `--base` 时，会依次尝试 `master`、`main`、`origin/master` 和 `origin/main`。默认单个文件最多读取 200 KB，全部源码正文最多读取 2 MB。当前阶段只输出资料，不生成正式测试用例。

## 5.1 动态业务影响分析

`knowledge prepare` 在 PRD 确认后自动分析，`knowledge context` 现场读取 Git 时也会分析。需要在没有飞书或设备的情况下单独检查影响时，可以运行下面的命令。

```bash
python3 -m knowledge impact \
  --repo /path/to/ios/app --base master --head feature \
  --h5-repo /path/to/gs-vue/apps/homework-h5 --h5-head HEAD \
  --output /tmp/impact.json --pretty
```

`knowledge impact` 等同于 `knowledge changes --impact`。输出包括源码，请把 JSON 留在本地。只分析一个仓库时省略两项 H5 参数，主仓库也可以是 H5。指定辅助 H5 目录后按其提交快照查找跨端关联，默认使用该仓库的 HEAD。要分析 H5 自身的分支差异，将其作为主仓库传给 `--repo`。

差异以基准和目标提交的共同祖先为起点。无需切换分支。若开发分支已合入基准，`head_already_in_base` 表示此时没有待合入的差异。复查历史需求时可显式指定合并前的基准提交。目录参数限定扫描范围，传入单仓库中的应用子目录时，不会继续读取兄弟应用的源码。变更路径相对仓库根目录，辅助 H5 路径前缀为 `h5:`。

### 读取 data.impact

| 字段 | 审核方法 |
| --- | --- |
| `snapshots`、`mode` | 核对主仓库的目标提交、共同祖先和辅助 H5 的提交。旧版 Git JSON 仅分析内嵌内容，标为 `embedded`。 |
| `affected_files` | 查看页面、组件、桥接、服务和其他模块。按 `role` 区分直接改动、调用方、依赖和跨端候选，沿 `via` 回溯。用 `changed_methods` 核对可能受影响的方法。 |
| `sources` | 关联文件完整正文。已在 `data.git.changed_files` 的变更正文不重复保存，独立分析命令中对应 `data.changed_files`。删除文件使用共同祖先的正文。 |
| `relationships`、`shared_components` | 顺着来源文件和行号检查调用、组件使用、类型引用、导入及头文件对应关系。多个文件引用同一模块只表示可能复用，查看消费者是否经过改动的逻辑。 |
| `features` | 从完整源码提取控件、事件和功能信号。区分原有、新出现、已移除、关联文件中的线索和无法比较的线索。行号从 1 开始，`snapshot` 区分目标与共同祖先。 |
| `risks` | 优先检查变更方法和行内的线索，再看同页原功能、手势冲突、页面返回及共享组件调用方。每项均需核实，缺少产品依据时标注待确认。 |
| `gaps`、`limitations` | 核对同名符号、未解析导入、源码缺失、扫描或输出上限。缺少结果不能证明没有风险。 |

分析器以本地静态匹配识别 Objective-C、Swift、Vue、JavaScript 和 TypeScript 的常见写法。两个端点出现相同事件名时标记为 `bridge_candidate`，还需检查实际注册和回调。公共路由中未涉及本次修改的事件保留在 `other_bridge_candidates`。动态分派、跨包别名、服务端开关和运行时行为可能需要额外核对。分析不会远程调用模型、建立持久知识库、执行测试或写入候选及正式用例。

分析最多扩展两层、48 个关联文件。每个节点优先保留变更相关的关系，其余最多再展开 6 个。每个快照扫描上限 80 MB，单文件上限 1 MB。输出正文默认每个文件不超过 200 KB，变更与关联文件合计不超过 2 MB。受限的文件不会以截断片段冒充完整源码。需要补查时，按记录的仓库、提交和相对路径执行 `git show '<commit>:<path>'`，辅助 H5 文件先去掉 `h5:` 前缀。

## 5.2 历史经验关联分析

`knowledge prepare` 确认 PRD 后和 `knowledge context` 合并资料时自动生成 `data.impact_history`。两者与 `data.history` 共用一次本地扫描。单独运行 `knowledge impact` 只分析源码。已有 PRD 和 Git 结果时，可用下节的离线合并命令刷新历史关联，无需重新读取飞书或切换分支。

1. 按 `risks[].risk_index` 回查 `data.impact.risks` 中从 0 开始的对应项，结合文件、行号、快照和原始风险描述判断回归范围。`page_hints` 记录文件名和历史用例的关联词，公共组件的 `related_refs` 可用于查找调用方用例。页面、事件和调用关系都需人工核实。
2. 按 `matches[].ref` 查看 `references` 中的来源、套件、版本、历史执行记录及成功率。检索遍历同 App 的全部合格用例及完整脱敏步骤，不受 `history.matches` 的条数或步骤窗口限制。每项最多展示 5 个匹配，按场景、证据类型和经平滑的成功率排序，`match_count` 保留匹配总数。
3. `step` 和数字形式的 `check` 使用原 JSON 从 1 开始的步骤序号。`final` 指最终断言，`goal:N` 指第 N 个业务目标。只有明确绑定单个动作的目标才能作为对应断言。操作和断言间的其他动作会中断关联。`next_back` 单列后续第一次返回及紧接着观察到的相关断言文案，需核对返回的是哪个页面。

| 状态 | 审核要点 |
| --- | --- |
| `action_asserted` | 找到对应场景、操作和结果状态断言。仍需核对风险中其余条件和实际运行结果。 |
| `partial` | 仅找到文案、入口或操作，缺少明确状态证据。例如选择 1.5X 后再次看到相同文字，仍要确认实际速率及拍照返回后的状态。 |
| `review` | 场景不明、只有标题、已删除行为、源码事件或依赖关系。先核实适用范围。 |
| `no_match` | 有可检索脚本，未找到相关证据。坐标和普通查找滑动不能证明操作过进度条。 |
| `no_history` | 无可用脚本。检查 `gaps` 中目录不可用、文件损坏等提示。 |

只读取正式用例和有同版本成功证据的 Agent 路径。普通候选不参与，晋级前后内容相同的版本合并引用。探索成功、独立执行表现和脚本中写出的断言分别记录。旧报告缺少套件或用例标识会标记 `unversioned_report` 并跳过。空差异需核对 `data.impact.gaps`。统计按源码风险条目计数，不能换算为业务覆盖率。

场景关联使用文件名、用例标题、标识及界面文字。通用控件按文本匹配，常见操作使用内置的文案和状态规则。未识别的行为需要回查源码和原脚本。分析不建立单独的业务知识库，不执行测试，也不改写用例。

## 5.3 生成补充回归用例

`prepare` 和 `context` 自动输出 `data.regression_plan`。它包含供 Codex 编写用例的场景草案和核实清单。用户要求生成候选时，Codex 依照当前 PRD、源码和测试数据将适用的草案写成 Tapwright JSON。运行分析命令本身不会写入用例仓库。

| 建议顺序 | 来源 | 编写方式 |
| --- | --- | --- |
| P0 · change | 源码中新出现的功能线索 | 先与 PRD 主流程核对，合并相同目标 |
| P1 · regression | 变更页面或模块原有功能 | 核对原有交互及与新增功能的衔接 |
| P2 · related | 关联页面或组件 | 确认调用关系，补充实际受影响的业务入口 |

同一目录下的 Objective-C 头文件和实现按功能归组，优先选择实现。每个场景保留稳定的 `REG-` 编号、来源、风险序号、优先级、前置条件、操作和预期。`history_refs` 对应本次 `impact_history.references`。按 `strategy` 选择新增、扩充、适配或核实。文案和事件通过静态规则关联，未识别的事件、移除行为、共享依赖和桥接线索进入 `review`。`requires_confirmation` 提示需要核实适用性。空差异时查看 `source_gaps`，照常核对 PRD。

编写时在 `candidate.json` 相应的 `cases[]` 条目添加 `regression_ids` 字符串数组，值取自本次草案的 `id`。同一条候选可以关联多个场景。审核表注明候选编号、风险来源、操作和可观察结果，无法自动化的场景给出人工检查步骤。用本次分析上下文做离线检查。

```bash
python3 -m knowledge candidates validate \
  --input "学什么测试用例仓库/candidate_cases/$suite" \
  --context /tmp/analysis-context.json
```

不传 `--context` 时保留原有结构校验。传入后额外检查当前候选 JSON 的操作与断言，不采信历史通过记录或仅在清单中声明的覆盖。查看 `regression.cases` 的 `missing`、`partial` 和 `review`，结合 `warnings` 补查返回后的状态断言及失效编号。`action_asserted` 仅说明存在一组匹配的状态断言。图标、坐标和复杂手势需要回查脚本。这些提示不会改变审核、执行或晋级权限。

## 5.4 本地影响分析缓存

`prepare` 确认 PRD 后、`context` 现场读取 Git 时以及 `impact` 和 `changes --impact` 默认复用本地源码影响分析。日常命令无需改动。

每次先解析当前分支对应的提交，读取本次 Git 差异。主仓库路径、分析子目录、基准提交、共同祖先、目标提交、辅助 H5 仓库及其范围和提交、变更文件、扫描限制和分析代码共同决定缓存键。只要其中一项变化就重新分析该组合。工作区尚未提交的修改不参与 Git 快照分析。

缓存仅保存静态分析结果，如关系、路径、方法名、控件文案、风险及摘要。源码正文在命中时按原提交从本地 Git 重新读取并校验，删除文件使用共同祖先。PRD 正文继续使用独立的飞书缓存。每次合并上下文时都重新检索正式用例、Agent 路径和执行报告，再生成回归草案。

查看 `data.impact_cache.status` 了解本次行为。

| 状态 | 含义 |
| --- | --- |
| `miss` / `hit` | 首次分析并保存 / 复用已有分析 |
| `refreshed` / `disabled` | 强制刷新 / 本次跳过缓存读写 |
| `rebuilt` | 缓存损坏或与源码校验不一致，已重新计算 |
| `skipped` / `offline` | 没有可分析的源码差异 / 通过 `--git-json` 合并已有资料 |
| `unavailable` / `too_large` | 缓存不可用或单条超过 8 MiB，仍返回实际分析结果 |

需要重算时追加 `--impact-refresh`，临时禁用时追加 `--no-impact-cache`。两者互斥，均不改变 `--prd-refresh` 的行为。离线合并不会访问 Git 或影响分析缓存，若要刷新请使用原仓库参数。

默认目录为框架根目录的 `knowledge_cache/impact/`，已由 Git 忽略。可通过 `--impact-cache-dir` 指定其他本地专用目录。缓存按最近访问时间保留最多 32 条、总计不超过 64 MiB，写入使用临时文件和原子替换。缓存包含内部业务信息，请留在本机。

## 第三阶段：合并为 Codex 分析上下文

将已经读取的 PRD JSON 和 Git JSON 合并为一个上下文文件：

```bash
python3 -m knowledge context \
  --prd-json /tmp/prd-check.json \
  --git-json /tmp/app-git-changes.json \
  --output /tmp/analysis-context.json \
  --pretty
```

也可以省略两个 JSON 参数，让命令现场读取飞书和 Git。上下文文件供 Codex 生成候选用例，当前不会自动修改正式 `flows/`。

Codex 生成候选草稿后，可以先校验：

```bash
python3 -m knowledge candidates validate --input '/path/to/candidate-suite'
```

推荐按一个需求建立一个候选目录。目录名称使用需求文档标题生成，目录内放一份审核清单、每条用例一个 JSON，以及一份按顺序介绍全部用例的 Markdown。Markdown 至少应说明测试目标、前置条件、操作步骤、预期结果、测试数据、PRD 和源码依据、回归范围、风险以及当前缺口。

推荐的候选目录结构如下：

```text
学什么测试用例仓库/candidate_cases/
└── 家长端购课需求/
    ├── candidate.json
    ├── 01-course-list.json
    ├── 02-cart-add.json
    └── test-plan.md
```

## 审核与晋级

先校验候选，查看 `revision` 和当前有效的 `review_status`。

```bash
draft='学什么测试用例仓库/candidate_cases/V6.0.9_多个作业线上提交'
flows='学什么测试用例仓库/flows'
python3 -m knowledge candidates validate --input "$draft"
```

用户确认已审核后，将实际审阅的版本摘要填入下方变量。审核只更新候选清单。用例、顺序、需求信息或审核表变化后，旧审核记录仍保留，新内容按待审核处理。历史套件只有 `approved` 且缺少版本摘要时仍可运行，晋级前需核对版本并记录审核。

```bash
revision='替换为已审阅的 revision'
python3 -m knowledge candidates review --input "$draft" --status approved --revision "$revision"
```

仅在用户明确要求晋级时，先查看差异再发布。发布后保留候选。测试结果不触发发布，路径回放的晋升也不会发布用例。

```bash
python3 -m knowledge candidates promote --input "$draft" --flows-dir "$flows" --dry-run
python3 -m knowledge candidates promote --input "$draft" --flows-dir "$flows"
```

已有同名正式套件时默认拒绝覆盖。用户明确要求整套覆盖后才追加 `--overwrite`。旧套件完整移至用例仓库的 `.case-backups/<标识>/<需求目录>/`，位置见输出的 `backup`。预览中的 `old_only` 文件仅留在备份中。新目录只包含清单列出的正式用例、审核表和顺序文件，写入失败时恢复原目录。

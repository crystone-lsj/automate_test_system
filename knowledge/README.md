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

第二阶段读取开发分支相对 `main` 或 `master` 的提交记录、变更文件和源码正文。源码只从本地工作区读取，不上传到飞书或其他远程服务。

```bash
python3 -m knowledge changes \
  --repo . \
  --base main \
  --pretty \
  --output /tmp/git-changes.json
```

不指定 `--base` 时，会依次尝试 `master`、`main`、`origin/master` 和 `origin/main`。默认单个文件最多读取 200 KB，全部源码正文最多读取 2 MB。当前阶段只输出资料，不生成正式测试用例。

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

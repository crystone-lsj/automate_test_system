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

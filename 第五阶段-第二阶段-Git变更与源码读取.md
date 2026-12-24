# 第五阶段第二阶段：本地 Git 变更与源码读取

这一阶段承接第一阶段的飞书 PRD 读取，只读取开发人员本地 Git 工作区中的变更，暂不生成正式测试用例。

## 目标

- 读取当前分支相对 `master` 或 `main` 的提交记录。
- 读取变更文件的状态、增删行数和路径。
- 对常见源码文件读取当前工作区正文。
- 传入 monorepo 内的子目录时，只分析该子目录下的变更。
- 将结果输出为 JSON，供后续候选用例生成使用。

## 命令

在当前仓库读取当前分支相对 `main` 的变更：

```bash
python3 -m knowledge changes \
  --repo /path/to/app \
  --base main \
  --pretty \
  --output /tmp/git-changes.json
```

如果主分支叫 `master`，改成：

```bash
python3 -m knowledge changes --repo . --base master --pretty
```

不指定 `--base` 时，程序依次尝试 `master`、`main`、`origin/master` 和 `origin/main`。

## 输出内容

输出中的 `commits` 包含提交哈希、作者、时间和提交说明。`changed_files` 包含：

- 文件状态和路径
- 增加、删除行数
- 是否属于源码候选
- 当前工作区正文
- 文件大小限制或跳过原因

如果 `--repo` 是 monorepo 内的子目录，输出中的 `repository` 是 Git 根目录，`scope` 是传入目录相对 Git 根目录的路径。`changed_files` 只保留该范围内的文件。

默认单文件最多读取 200 KB，所有文件正文最多读取 2 MB。超过限制的文件只保留元数据，不会被截断后误当成完整源码。

常见构建产物目录，例如 `build`、`DerivedData`、`Pods`、`Carthage`、`node_modules` 和 `xcuserdata`，会从 `changed_files` 中排除，数量记录在 `ignored_generated_files`。

## 当前边界

- 只读取本地 Git，不上传源码。
- 不修改分支、提交或工作区。
- 不读取未被 Git 变更覆盖的全部源码。
- 不自动生成测试用例，不修改 `学什么测试用例仓库`。
- 不替代 PRD 读取，也不建立向量数据库。

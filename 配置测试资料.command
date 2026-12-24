#!/bin/zsh
set -euo pipefail
cd "${0:A:h}"
print '当前版本使用声明式 JSON flows。'
print '测试用例目录：学什么测试用例仓库/flows'
print '如需修改用例，请直接编辑对应 JSON 文件，或让 Codex 根据 PRD 生成候选 flow。'
printf '\nPRD读取示例：\n'
printf "python3 -m knowledge --path '业务产品部/产品文档/400_高思运营/324_家长端' --limit 10 --pretty\n"

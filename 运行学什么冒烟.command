#!/bin/zsh
set -euo pipefail

project_dir=${0:A:h}
cd "$project_dir"
source "$project_dir/本地环境.zsh"
load_local_signing

python_bin=${PYTHON_BIN:-$(command -v python3 || true)}
if [[ -z "$python_bin" ]]; then
  print -u2 '找不到 python3。请安装 Python 3.11 或更高版本。'
  exit 2
fi

case_root=${IOS_TEST_CASE_ROOT:-$project_dir/学什么测试用例仓库/flows}
if [[ ! -d "$case_root" ]]; then
  print -u2 "找不到 JSON 用例目录：$case_root"
  exit 2
fi

print '可用测试用例：'
"$python_bin" -m runner --case-root "$case_root" list
print
IFS= read -r 'case_id?请输入要执行的 case_id：' || exit 1
[[ -n "$case_id" ]] || exit 0
exec "$python_bin" -m runner --case-root "$case_root" start "$case_id"

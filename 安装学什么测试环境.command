#!/bin/zsh
set -euo pipefail

project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
load_local_signing

python_bin=${PYTHON_BIN:-$(command -v python3 || true)}
if [[ -z "$python_bin" ]]; then
  print -u2 '找不到 python3。请安装 Python 3.11 或更高版本。'
  exit 1
fi

tapwright_bin=${TAPWRIGHT_BIN:-$project_dir/.ios-smoke-tools/ft-tw-poc/bin/tapwright}
if [[ ! -x "$tapwright_bin" ]]; then
  print -u2 "找不到官方 Tapwright 可执行文件：$tapwright_bin"
  print -u2 '请先按 Tapwright 官方方式安装，并设置 TAPWRIGHT_BIN。'
  exit 1
fi

print '检查官方 Tapwright 环境……'
"$python_bin" -m runner health 2>/dev/null || "$python_bin" - <<'PY'
from pathlib import Path
import os
path = Path(os.environ.get('TAPWRIGHT_BIN', '.ios-smoke-tools/ft-tw-poc/bin/tapwright'))
print({'tapwright_executable': path.exists() and os.access(path, os.X_OK)})
PY
print '环境检查完成。测试用例使用 JSON flows，运行入口是「运行学什么冒烟.command」。'

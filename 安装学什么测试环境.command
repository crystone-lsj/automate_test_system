#!/bin/zsh
set -euo pipefail

project_dir=${0:A:h}
cd "$project_dir"
source "$project_dir/本地环境.zsh"
load_local_signing

python_bin=${PYTHON_BIN:-$(command -v python3 || true)}
if [[ -z "$python_bin" ]]; then
  print -u2 '找不到 python3。请安装 Python 3.11 或更高版本。'
  exit 1
fi

venv="$project_dir/.ios-smoke-tools/ft-tw-poc"
tapwright_bin="$TAPWRIGHT_BIN"
if [[ -x "$tapwright_bin" ]]; then
  tapwright_python=$("$python_bin" -m device.tapwright_env "$tapwright_bin")
elif [[ "$tapwright_bin" == "$venv/bin/tapwright" ]]; then
  tapwright_python="$venv/bin/python"
  if [[ ! -x "$tapwright_python" ]]; then
    creator=${PYTHON_BIN:-$(command -v python3.12 || command -v python3.11 || print -r -- "$python_bin")}
    "$creator" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || {
      print -u2 '创建 Tapwright 环境需要 Python 3.11 或更高版本，可通过 PYTHON_BIN 指定。'
      exit 1
    }
    "$creator" -m venv "$venv"
  fi
else
  print -u2 "请核对 TAPWRIGHT_BIN，找不到可执行文件 $tapwright_bin"
  exit 1
fi

if [[ -n "$tapwright_python" ]]; then
  print '在 Tapwright 所在环境安装 OCR 扩展……'
  if ! "$tapwright_python" -m pip install 'tapwright[ocr]==2.2.0'; then
    print -u2 '警告：OCR 扩展安装失败，仍可使用原生元素、截图和 Agent 接管。'
    if [[ ! -x "$tapwright_bin" ]]; then
      "$tapwright_python" -m pip install 'tapwright==2.2.0'
    fi
  fi
else
  print -u2 '警告：未定位 Tapwright 的 Python，已跳过 OCR 安装。'
fi
[[ -x "$tapwright_bin" ]] || { print -u2 'Tapwright 基础安装失败。'; exit 1; }
print '检查官方 Tapwright 环境……'
"$python_bin" -m runner health || { print -u2 '请根据上方检查结果补齐基础测试环境。'; exit 1; }
print '环境检查完成。如已运行 Tapwright 服务，请重新启动服务以加载新依赖。'

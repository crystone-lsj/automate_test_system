#!/bin/zsh
set -eu
cd "${0:A:h}"
source ./本地环境.zsh
choose_test_node
"$node_bin" analysis/terminal.mjs --manage

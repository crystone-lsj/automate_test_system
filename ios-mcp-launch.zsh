#!/bin/zsh
set -eu
project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
load_local_signing
choose_test_node
cd "$project_dir"
exec "$node_bin" "$project_dir/ios-codex-mcp.mjs"

# 由安装和运行入口共同加载。支持 Finder 启动时的精简 PATH。
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

choose_test_node() {
  local candidate default_node
  local -a candidates
  default_node=$(whence -p node 2>/dev/null) || default_node=''
  if [[ -n ${IOS_SMOKE_NODE:-} ]]; then
    candidates=("$IOS_SMOKE_NODE")
  else
    candidates=("$default_node" "${NVM_DIR:-$HOME/.nvm}"/versions/node/v24.*/bin/node(NOn) /opt/homebrew/opt/node@24/bin/node /usr/local/opt/node@24/bin/node)
  fi
  for candidate in "${candidates[@]}"; do
    if [[ -x "$candidate" ]] && "$candidate" -e 'const [major, minor] = process.versions.node.split(".").map(Number); process.exit(major === 24 && minor >= 15 ? 0 : 1)'; then
      node_bin="$candidate"
      export PATH="${node_bin:h}:$PATH"
      return 0
    fi
  done
  print -u2 '请安装 Node.js 24.15 或更高的 24.x 版本。也可用 IOS_SMOKE_NODE 指定 Node 可执行文件的绝对路径。'
  return 1
}

load_local_signing() {
  local local_config="$project_dir/.ios-smoke.local.zsh"
  if [[ ! -f "$local_config" ]]; then
    local_config="$project_dir/ios-smoke-signing.zsh"
  fi
  if [[ -f "$local_config" ]]; then
    source "$local_config"
  fi
}

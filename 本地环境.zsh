# 由安装和运行入口共同加载。支持 Finder 启动时的精简 PATH。
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

export TAPWRIGHT_BIN=${TAPWRIGHT_BIN:-"${0:A:h}/.ios-smoke-tools/ft-tw-poc/bin/tapwright"}

load_local_signing() {
  local local_config="$project_dir/.ios-smoke.local.zsh"
  if [[ -f "$local_config" ]]; then
    source "$local_config"
  fi
}

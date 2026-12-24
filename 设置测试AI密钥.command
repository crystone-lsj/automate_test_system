#!/bin/zsh
set -euo pipefail
umask 077
project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
cd "$project_dir"
folder="$project_dir/.ios-smoke-tools"
mkdir -p "$folder"
config_file="$folder/recovery.local.json"
base="https://api.openai.com/v1"
model="gpt-6-sol"
if [[ -f "$config_file" ]]; then
  defaults=$(/usr/bin/python3 - "$config_file" <<'PY'
import json, sys
try:
    value = json.loads(open(sys.argv[1], encoding='utf-8').read())
except Exception:
    value = {}
print(value.get('baseUrl') or 'https://api.openai.com/v1')
print(value.get('model') or 'gpt-6-sol')
PY
  )
  base=${defaults%%$'\n'*}
  model=${defaults##*$'\n'}
fi
print -r -- "输入提供商的 HTTPS API 地址，回车使用 $base"
IFS= read -r selected_base || exit 1
base=${selected_base:-$base}
print -r -- "输入模型名称，回车使用 $model"
IFS= read -r selected_model || exit 1
model=${selected_model:-$model}
print -r -- "请输入 $base 的 API Key。输入时不显示字符，回车保存，留空取消。"
IFS= read -rs recovery_key || exit 1
print
if [[ -z "$recovery_key" ]]; then
  print '已取消，原配置未变。'
  exit 0
fi
RECOVERY_KEY="$recovery_key" /usr/bin/python3 - "$config_file" "$base" "$model" <<'PY'
import json, os, secrets, sys, tempfile
from urllib.parse import urlparse
path, base_url, model = sys.argv[1:]
key = os.environ.get('RECOVERY_KEY', '').strip()
parsed = urlparse(base_url)
if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.query or parsed.fragment or not model or any(ch.isspace() for ch in model) or len(key) < 12 or any(ch.isspace() for ch in key):
    raise SystemExit('请检查 HTTPS 网关地址、模型和密钥格式。原配置未变。')
folder = os.path.dirname(path) or '.'
fd, temp = tempfile.mkstemp(prefix=os.path.basename(path) + '.', suffix='.tmp', dir=folder, text=True)
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump({'baseUrl': base_url, 'model': model, 'key': key}, stream, ensure_ascii=False)
        stream.write('\n')
    os.replace(temp, path)
finally:
    try: os.unlink(temp)
    except FileNotFoundError: pass
PY
unset recovery_key
print '已保存到当前 Mac，下次启动测试时生效。'

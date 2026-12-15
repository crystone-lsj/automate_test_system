#!/bin/zsh
set -euo pipefail
umask 077
project_dir=${0:A:h}
source "$project_dir/本地环境.zsh"
choose_test_node
cd "$project_dir"
folder="$project_dir/.ios-smoke-tools"
mkdir -p "$folder"
config_file="$folder/recovery.local.json"
defaults=$("$node_bin" --input-type=module -e '
  import {readRecoveryConfig} from "./ios-stall-recovery.mjs";
  const cfg = await readRecoveryConfig(process.argv[1], {});
  console.log(cfg.baseUrl || "https://api.openai.com/v1");
  console.log(cfg.model || "gpt-6-sol");
' "$folder")
base=${defaults%%$'\n'*}
model=${defaults##*$'\n'}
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
print -rn -- "$recovery_key" | "$node_bin" --input-type=module -e '
  import { readFileSync, renameSync, writeFileSync } from "node:fs";
  import { randomUUID } from "node:crypto";
  const [path,baseUrl,model] = process.argv.slice(1);
  const key = readFileSync(0, "utf8").trim();
  let url;
  try { url = new URL(baseUrl); } catch {}
  if (!url || url.protocol !== "https:" || url.username || url.password || url.search || url.hash ||
      !/^[a-zA-Z0-9_.:-]+$/.test(model) || key.length < 12 || /\s/.test(key)) {
    console.error("请检查 HTTPS 网关地址、模型和密钥格式。原配置未变。");
    process.exit(2);
  }
  const temp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(temp, JSON.stringify({baseUrl, model, key}) + "\n", {mode:0o600,flag:"wx"});
  renameSync(temp,path);
' "$config_file" "$base" "$model"
unset recovery_key
print '已保存到当前 Mac，下次启动测试时生效。'

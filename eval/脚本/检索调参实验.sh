#!/bin/bash
# 检索调参实验：在知识库副本 + 临时状态目录上，对比 hybrid 模式下 RRF k=10/60/200。
# 全程不碰线上：KB_STATE、KB_AI_QUEUE 都指向 /tmp，百炼 Key 只从评测专用的 .env 读。
# 用法（服务器）：bash 检索调参实验.sh
set -euo pipefail
EXP=/tmp/rrf-exp
PY=/opt/devpilot/eval-verify/venv/bin/python
SET=/var/lib/kb-eval/work/sets/检索基准-v3-dev.json

mkdir -p "$EXP/kb" "$EXP/state" "$EXP/queue" "$EXP/results"
rm -rf "$EXP/kb/acme-travel"
cp -r /var/lib/devpilot/library/acme-travel "$EXP/kb/"

export KB_STATE="$EXP/state" KB_AI_QUEUE="$EXP/queue"
export KB_EVAL_BAILIAN_KEY="$(grep '^DASHSCOPE_API_KEY=' /var/lib/kb-eval/work/.env | cut -d= -f2-)"

run() {  # $1=k  其余参数原样传给评测脚本
  local k=$1; shift
  echo "========== rrf_k=$k =========="
  "$PY" "$EXP/lib/检索离线评测.py" --src "$EXP/src" --kb "$EXP/kb/acme-travel" \
    --state "$EXP/state/kb" --set "$SET" --config "$EXP/配置/hybrid-rrf-k$k.json" \
    --out "$EXP/results/k$k.json" "$@" | tee "$EXP/results/k$k.txt"
}

# 索引已建好就不重复建（建索引要调百炼几十次，偶尔会网络超时）
if [ -d "$EXP/state/vectors" ]; then run 60; else run 60 --build-index; fi
run 10 --compare "$EXP/results/k60.json"
run 200 --compare "$EXP/results/k60.json"
echo "结果在 $EXP/results/"

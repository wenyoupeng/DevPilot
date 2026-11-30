#!/bin/bash
# 第 3 阶段：真实 embedding × Milvus 内建 BM25 的 hybrid_search 评测（dev 集）。
# 用法（服务器）：bash run_spike_hybrid.sh [评测集路径]
set -euo pipefail
cd /var/lib/kb-eval/milvus-spike
set -a
. /var/lib/kb-eval/work/.env
set +a
exec venv/bin/python spike_milvus_hybrid_eval.py \
  --kb '/var/lib/devpilot/library/acme-travel' \
  --set "${1:-/var/lib/kb-eval/work/sets/检索基准-v3-dev.json}" \
  --db '/var/lib/kb-eval/milvus-spike/spike-hybrid.db'

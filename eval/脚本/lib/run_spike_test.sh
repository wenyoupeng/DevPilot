#!/bin/bash
# 第 3 阶段：在 test 集（210 题）上复跑 Milvus Lite 混合检索 spike，验证 dev 结论可泛化。
# 用法（服务器）：bash run_spike_test.sh [--limit N]
set -euo pipefail
cd /var/lib/kb-eval/milvus-spike
set -a
. /var/lib/kb-eval/work/.env
set +a
exec venv/bin/python spike_milvus_lite.py \
  --kb '/var/lib/devpilot/library/acme-travel' \
  --set '/var/lib/kb-eval/work/sets/检索基准-v3-test.json' \
  --db '/var/lib/kb-eval/milvus-spike/spike-test.db' \
  "$@"

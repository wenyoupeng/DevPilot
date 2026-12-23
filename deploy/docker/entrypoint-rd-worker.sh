#!/usr/bin/env bash
set -euo pipefail
exec python -m devpilot.rd.local_worker \
  --auth-dir /var/lib/kb-mcp \
  --rd-dir /var/lib/kb-mcp/rd \
  --origin /var/lib/kb-mcp/rd/origin \
  --project-id "${RD_PROJECT_ID:?need RD_PROJECT_ID}" \
  --holder kb-rd-worker \
  --lease-seconds 60 --grace-seconds 15 --heartbeat-seconds 5 --idle-wait 5 \
  --runtime-config /var/lib/kb-rd/runtime-config.json

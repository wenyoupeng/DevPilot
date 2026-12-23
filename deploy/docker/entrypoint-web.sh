#!/usr/bin/env bash
set -euo pipefail
exec python -m uvicorn devpilot.api.server:app \
  --host 0.0.0.0 --port 18765 --proxy-headers --forwarded-allow-ips '*' \
  --no-access-log --limit-concurrency 24 --timeout-keep-alive 10

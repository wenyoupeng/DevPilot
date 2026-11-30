#!/usr/bin/env bash
set -euo pipefail
umask 077
ssh -n -T gitee-devpilot || true
git ls-remote git@example.com:acme/knowledge-base.git refs/heads/main </dev/null
if [ ! -e /opt/devpilot/knowledge-base ]; then
  git clone --branch main git@example.com:acme/knowledge-base.git /opt/devpilot/knowledge-base </dev/null
fi
cd /opt/devpilot/knowledge-base
git config user.name 'DevPilot Sync'
git config user.email 'devpilot@example.invalid'
git config core.quotepath false
python3 .kb-sync/sync.py </dev/null
git status --short

#!/usr/bin/env bash
set -euo pipefail
umask 077
: "${KB_KNOWLEDGE_GIT_REMOTE:?Set the approved knowledge Git remote}"
git ls-remote -- "$KB_KNOWLEDGE_GIT_REMOTE" refs/heads/main </dev/null
if [ ! -e /opt/agent-kb/wen-knowledge-base ]; then
  git clone --branch main -- "$KB_KNOWLEDGE_GIT_REMOTE" /opt/agent-kb/wen-knowledge-base </dev/null
fi
cd /opt/agent-kb/wen-knowledge-base
git config user.name 'DevPilot Sync'
git config user.email 'sync@example.invalid'
git config core.quotepath false
python3 .kb-sync/sync.py </dev/null
git status --short

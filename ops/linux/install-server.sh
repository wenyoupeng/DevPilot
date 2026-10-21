#!/usr/bin/env bash
set -euo pipefail
umask 077
ssh -n -T gitee-wen-kb || true
git ls-remote git@gitee-wen-kb:wen155/wen-knowledge-base.git refs/heads/main </dev/null
if [ ! -e /opt/agent-kb/wen-knowledge-base ]; then
  git clone --branch main git@gitee-wen-kb:wen155/wen-knowledge-base.git /opt/agent-kb/wen-knowledge-base </dev/null
fi
cd /opt/agent-kb/wen-knowledge-base
git config user.name '温有鹏（阿里云同步）'
git config user.email '16085681+wen155@user.noreply.gitee.com'
git config core.quotepath false
python3 .kb-sync/sync.py </dev/null
git status --short

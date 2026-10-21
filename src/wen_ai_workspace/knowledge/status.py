"""Run as agentops, outside the public MCP service. Never invokes remote Git actions."""
import json
import os
from pathlib import Path
import subprocess
import time

repo = '/opt/agent-kb/wen-knowledge-base'
target = Path(os.environ.get('KB_STATUS_FILE', '/opt/agent-kb/mcp-server/status/sync.json'))
env = dict(os.environ, GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0')


def git(*args):
    return subprocess.check_output(['git', '-C', repo, *args], env=env, timeout=15)


try:
    data = {'observed_at': time.time(), 'head': git('rev-parse', 'HEAD').decode().strip(),
            'changed_entries': len([s for s in git('status', '--porcelain=v1', '-z').split(b'\0') if s]),
            'unmerged_entries': len([s for s in git('ls-files', '-u', '-z').split(b'\0') if s]),
            'sync_schedule': 'server daily 03:00 Asia/Shanghai; snapshot is local status, not remote freshness'}
except (OSError, subprocess.SubprocessError):
    data = {'observed_at': time.time(), 'state': 'Git status unavailable'}
target.parent.mkdir(parents=True, exist_ok=True)
temp = target.with_suffix('.tmp')
temp.write_text(json.dumps(data))
temp.chmod(0o644)
os.replace(temp, target)

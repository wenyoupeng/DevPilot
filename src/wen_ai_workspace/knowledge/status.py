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


def snapshot(company, destination):
    from wen_ai_workspace.knowledge.tenants import segment
    segment(company)
    try:
        data={'observed_at':time.time(),'head':git('rev-parse','HEAD').decode().strip(),
              'knowledge_path':company,
              'changed_entries':len([s for s in git('status','--porcelain=v1','-z','--',company).split(b'\0') if s]),
              'unmerged_entries':len([s for s in git('ls-files','-u','-z','--',company).split(b'\0') if s]),
              'sync_schedule':'server daily 03:00 Asia/Shanghai; snapshot is local status, not remote freshness'}
    except (OSError,subprocess.SubprocessError):data={'observed_at':time.time(),'knowledge_path':company,'state':'Git status unavailable'}
    destination.parent.mkdir(parents=True,exist_ok=True)
    temp=destination.with_suffix('.tmp');temp.write_text(json.dumps(data));temp.chmod(0o640);os.replace(temp,destination)

snapshot('中国旅游集团',target)
roster=Path('/var/lib/kb-mcp-inbox/.companies.json')
if roster.exists() and not roster.is_symlink() and roster.stat().st_size<=65536:
    import hashlib
    companies=json.loads(roster.read_text())
    if not isinstance(companies,list) or len(companies)>20:raise ValueError('Invalid roster')
    for row in companies:
        name=row['name']
        if name!='中国旅游集团':snapshot(name,target.with_name('sync-'+hashlib.sha256(name.encode()).hexdigest()[:16]+'.json'))

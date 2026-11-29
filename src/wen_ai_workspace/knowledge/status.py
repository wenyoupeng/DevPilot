"""Run as agentops, outside the public MCP service. Never invokes remote Git actions."""
import json
import os
from pathlib import Path
import subprocess
import time
from wen_ai_workspace.settings import DEFAULT_COMPANY

repo = '/opt/agent-kb/wen-knowledge-base'
target = Path(os.environ.get('KB_STATUS_FILE', '/opt/agent-kb/mcp-server/status/sync.json'))
env = dict(os.environ, GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0')


def git(*args,repository=repo):
    return subprocess.check_output(['git', '-C', repository, *args], env=env, timeout=15)


def snapshot(company, destination, repository=repo, schedule='03:00'):
    from wen_ai_workspace.knowledge.tenants import segment
    segment(company)
    try:
        data={'observed_at':time.time(),'head':git('rev-parse','HEAD',repository=repository).decode().strip(),
              'knowledge_path':company,
              'changed_entries':len([s for s in git('status','--porcelain=v1','-z','--',company,repository=repository).split(b'\0') if s]),
              'unmerged_entries':len([s for s in git('ls-files','-u','-z','--',company,repository=repository).split(b'\0') if s]),
              'sync_schedule':'server daily '+schedule+' Asia/Shanghai; snapshot is local status, not remote freshness'}
    except (OSError,subprocess.SubprocessError):data={'observed_at':time.time(),'knowledge_path':company,'state':'Git status unavailable'}
    if company=='个人项目':
        import hashlib
        report=Path('/var/lib/kb-mcp-export-'+hashlib.sha256(company.encode()).hexdigest()[:16])/'git-sync.json'
        if report.exists() and not report.is_symlink() and report.stat().st_size<=8192:
            recorded=json.loads(report.read_text())
            data['git_sync']={k:recorded[k] for k in ('status','observed_at','commit') if k in recorded}
    destination.parent.mkdir(parents=True,exist_ok=True)
    temp=destination.with_suffix('.tmp');temp.write_text(json.dumps(data));temp.chmod(0o640);os.replace(temp,destination)

from wen_ai_workspace.knowledge.storage import repositories
registry=repositories()
roster=Path('/var/lib/kb-mcp-inbox/.companies.json')
if roster.exists() and not roster.is_symlink() and roster.stat().st_size<=65536:
    import hashlib
    companies=json.loads(roster.read_text())
    if not isinstance(companies,list) or len(companies)>20:raise ValueError('Invalid roster')
    for row in companies:
        name=row['name']
        if name not in registry:continue
        output=target if name==DEFAULT_COMPANY else target.with_name('sync-'+hashlib.sha256(name.encode()).hexdigest()[:16]+'.json')
        snapshot(name,output,registry[name]['repo'],registry[name].get('schedule','not configured'))

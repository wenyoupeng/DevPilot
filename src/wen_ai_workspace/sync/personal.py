"""Personal repository sync, serialized with its inbox importer and isolated from work."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time
from wen_ai_workspace.knowledge.storage import repositories
from wen_ai_workspace.sync.engine import synchronize


def main():
    os.umask(0o077)
    info=repositories()['个人项目'];repo=Path(info['repo'])
    if repo!=repo.resolve():raise ValueError('Repository must not use symlinks')
    suffix=hashlib.sha256('个人项目'.encode()).hexdigest()[:16]
    state=Path('/var/lib/kb-mcp-export-'+suffix);state.mkdir(mode=0o700,exist_ok=True)
    with (state/'bridge.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        report={'observed_at':time.time(),'knowledge_path':'个人项目'}
        try:
            report.update(status='ok',commit=synchronize(repo,'main',state,'personal',expected_repository='personal-knowledge-base',namespace='个人项目'))
        except Exception:
            report['status']='failed';raise
        finally:
            target=state/'git-sync.json';temp=target.with_suffix('.tmp');temp.write_text(json.dumps(report));temp.chmod(0o600);os.replace(temp,target)


if __name__=='__main__':main()

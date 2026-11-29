"""Root-only, fixed personal-company provisioning. Repository is prepared separately."""
import json
import hashlib
import stat
import os
from pathlib import Path
import pwd
import re
import subprocess
import tempfile
from wen_ai_workspace.auth.store import AuthStore
from wen_ai_workspace.knowledge.storage import repositories
from wen_ai_workspace.knowledge.tenants import Tenants
from wen_ai_workspace.settings import DEFAULT_COMPANY


def main():
    if os.geteuid()!=0:raise ValueError('Administrator installation required')
    repo=Path('/opt/agent-kb/personal-knowledge-base')
    if repo.is_symlink() or not (repo/'.git').is_dir() or not (repo/'个人项目/00-知识库首页.md').is_file():raise ValueError('Prepare the private personal repository first')
    actual=subprocess.check_output(['runuser','-u','agentops','--','git','-C',str(repo),'remote','get-url','origin'],text=True).strip()
    if actual!=os.environ.get('KB_PERSONAL_GIT_REMOTE'):raise ValueError('Personal repository origin differs')
    mapping=repositories()
    if '个人项目' in mapping and mapping['个人项目']['repo']!=str(repo):raise ValueError('Existing personal repository configuration differs')
    mapping['个人项目']={'repo':str(repo),'schedule':'03:10'}
    path=Path('/etc/wen-knowledge-storage.json')
    fd,temp=tempfile.mkstemp(prefix='.wen-storage-',dir='/etc')
    try:
        with os.fdopen(fd,'w') as stream:
            os.fchmod(stream.fileno(),0o644);json.dump(mapping,stream,ensure_ascii=False);stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)
    subprocess.run(['install','-d','-o','agentops','-g','agentops','-m','2750','/var/lib/kb-mcp-library/个人项目'],check=True)
    subprocess.run(['setfacl','-m','u:kb-mcp:rx','-m','d:u:kb-mcp:rx','/var/lib/kb-mcp-library/个人项目'],check=True)
    subprocess.run(['install','-d','-o','kb-mcp','-g','kb-mcp','-m','2770','/var/lib/kb-mcp-inbox/个人项目'],check=True)
    subprocess.run(['setfacl','-m','u:agentops:rwx','-m','d:u:agentops:rwx','/var/lib/kb-mcp-inbox/个人项目'],check=True)
    state=Path('/var/lib/kb-mcp-export-'+hashlib.sha256('个人项目'.encode()).hexdigest()[:16])
    agent=pwd.getpwnam('agentops')
    if state.is_symlink():raise ValueError('Invalid personal sync state directory')
    if state.exists():
        info=state.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=agent.pw_uid or info.st_gid!=agent.pw_gid or stat.S_IMODE(info.st_mode)!=0o700:raise ValueError('Personal sync state permissions differ')
    else:subprocess.run(['install','-d','-o','agentops','-g','agentops','-m','700',str(state)],check=True)
    subprocess.run(['runuser','-u','agentops','--','/usr/bin/python3','-c',"import os,tempfile; fd,path=tempfile.mkstemp(dir="+repr(str(state))+"); os.write(fd,b'ok'); os.close(fd); os.unlink(path)"],check=True)
    store=AuthStore('/var/lib/kb-mcp','/etc/kb-mcp/auth.json')
    username = os.environ.get('KB_PROVISION_ADMIN', '')
    owner=next((u for u in store.users() if u['username']==username and u['role']=='admin' and u['enabled']),None)
    if not owner:raise ValueError('Personal workspace owner is unavailable')
    if not any(c['name']=='个人项目' for c in store.companies()):store.configure_company(username,'个人项目',{})
    Tenants(store,str(Path('/var/lib/kb-mcp-library') / DEFAULT_COMPANY),'/var/lib/kb-mcp-inbox','/var/lib/kb-mcp').publish()
    # Root execution must retain the service account's database and roster ownership.
    uid=pwd.getpwnam('kb-mcp').pw_uid;gid=pwd.getpwnam('kb-mcp').pw_gid
    for name in ('/var/lib/kb-mcp-inbox/.companies.json','/var/lib/kb-mcp/previews.sqlite3'):
        os.chown(name,uid,gid)
    logdir=Path('/home/agentops/.local/state/WenKnowledgeSync')
    for part in (logdir,*logdir.parents):
        if part.is_symlink() or (part.exists() and not part.is_dir()):raise ValueError('Invalid sync log directory')
    subprocess.run(['install','-d','-o','agentops','-g','agentops','-m','700',str(logdir)],check=True)
    prior=subprocess.run(['crontab','-u','agentops','-l'],capture_output=True,text=True)
    if prior.returncode not in (0,1):raise ValueError('Cannot read sync schedule')
    begin='# BEGIN WEN_PERSONAL_SYNC';end='# END WEN_PERSONAL_SYNC'
    if prior.stdout.count(begin)!=prior.stdout.count(end) or prior.stdout.count(begin)>1:raise ValueError('Personal cron markers differ')
    text=re.sub(re.escape(begin)+r'.*?'+re.escape(end)+r'\n?','',prior.stdout,flags=re.S)
    command='10 3 * * * PYTHONPATH=/opt/kb-mcp PYTHONDONTWRITEBYTECODE=1 /opt/kb-mcp/venv/bin/python -m wen_ai_workspace.sync.personal >> /home/agentops/.local/state/WenKnowledgeSync/personal-cron.log 2>&1'
    subprocess.run(['crontab','-u','agentops','-'],input=text.rstrip()+'\n\n'+begin+'\n'+command+'\n'+end+'\n',text=True,check=True)


if __name__=='__main__':main()

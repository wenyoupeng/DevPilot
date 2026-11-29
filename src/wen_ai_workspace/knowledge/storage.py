"""Root-managed company repository registry; never supplied by web clients."""
import json
import os
from pathlib import Path
import stat
from wen_ai_workspace.settings import DEFAULT_COMPANY

DEFAULT = DEFAULT_COMPANY


def repositories():
    path=Path(os.environ.get('KB_STORAGE_FILE','/etc/wen-knowledge-storage.json'))
    if not path.exists():return {DEFAULT:{'repo':'/opt/agent-kb/wen-knowledge-base','schedule':'03:00'}}
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>65536 or info.st_mode&0o022:raise ValueError('Invalid company storage registry')
        if str(path)=='/etc/wen-knowledge-storage.json' and info.st_uid!=0:raise ValueError('Storage registry must be root-owned')
        data=json.load(stream)
    from wen_ai_workspace.knowledge.tenants import segment
    if not isinstance(data,dict) or len(data)>20:raise ValueError('Invalid repository registry')
    allowed={DEFAULT:'/opt/agent-kb/wen-knowledge-base','个人项目':'/opt/agent-kb/personal-knowledge-base'}
    if DEFAULT not in data:raise ValueError('Original company storage is required')
    for name,row in data.items():
        segment(name);repo=Path(row['repo'])
        if name not in allowed or str(repo)!=allowed[name]:raise ValueError('Invalid repository root')
    return data

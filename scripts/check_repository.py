"""Fail closed on prohibited staged files and common credential formats; print paths only."""
from pathlib import Path
import re
import subprocess

ROOT=Path(__file__).resolve().parents[1]
DENIED={'auth.json','credentials.toml','initial-admin.json','client-secrets.json','root-command.txt'}
PATTERNS=[rb'-----BEGIN (?:OPENSSH|RSA|EC|DSA|PRIVATE|ENCRYPTED)[^\r\n]*PRIVATE KEY-----',
          rb'\b(?:sk-proj-|ghp_|github_pat_)[A-Za-z0-9_-]{20,}',
          rb'https?://[^\s/:@]+:[^\s/@]+@',
          rb'https?://[^\s/]+/s/[a-f0-9]{24,}',
          rb'scrypt\$32768\$8\$3\$[A-Za-z0-9+/=]{24}\$[A-Za-z0-9+/=]{44}']


def check():
    names=subprocess.check_output(['git','ls-files','--cached','-z'],cwd=ROOT).decode().split('\0')
    failures=[]
    for name in filter(None,names):
        path=Path(name)
        if path.name in DENIED or any(x in path.parts for x in ['.release','runtime','integration-fixtures','__pycache__']) or path.suffix in {'.pem','.key','.sqlite3','.log'}:
            failures.append((name,'prohibited file'));continue
        info=subprocess.check_output(['git','ls-files','--stage','--',name],cwd=ROOT).decode()
        if not info.startswith('100644 ') and not info.startswith('100755 '):
            failures.append((name,'unexpected Git entry type'));continue
        raw=subprocess.check_output(['git','show',':'+name],cwd=ROOT)
        if len(raw)>2*1024*1024: failures.append((name,'oversized source'));continue
        if any(re.search(pattern,raw,re.I) for pattern in PATTERNS):failures.append((name,'possible credential'))
    for name,reason in failures:print(reason+': '+name)
    if failures:raise SystemExit('Repository check failed; no credential values printed.')
    print(f'Repository check passed: {len(list(filter(None,names)))} staged source files; no credential values printed.')


if __name__=='__main__':check()

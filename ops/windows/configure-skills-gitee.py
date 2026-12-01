"""Provision the existing local Git credential to the isolated skill sync account.

Run after install-skills.sh prepare. No credential is printed or saved locally.
The remote helper only answers for the approved devpilot-skills repository path.
"""

import base64
import json
import os
import subprocess


def main():
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")
    result = subprocess.run(
        ["git", "-c", "credential.interactive=never", "credential", "fill"],
        input="protocol=https\nhost=gitee.com\npath=acme/devpilot-skills.git\n\n",
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
    )
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    secret = {key: values.get(key) for key in ("username", "password")}
    if result.returncode or not all(
        isinstance(v, str) and 0 < len(v) < 8192 and "\r" not in v and "\n" not in v
        for v in secret.values()
    ):
        raise ValueError("本机没有可用的 Gitee Git 凭据，请先通过系统凭据管理器登录目标仓库")
    code = """import grp,json,os,pathlib,secrets,stat,sys
root=pathlib.Path('/etc/kb-skills-sync')
info=root.lstat()
gid=grp.getgrnam('kb-skills-sync').gr_gid
if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022 or info.st_gid!=gid:raise SystemExit('Invalid credential directory')
raw=sys.stdin.buffer.read(16385)
if len(raw)>16384:raise SystemExit('Credential too large')
data=json.loads(raw)
if not all(isinstance(data.get(k),str) and 0<len(data[k])<8192 and '\\n' not in data[k] and '\\r' not in data[k] for k in ('username','password')):raise SystemExit('Invalid credential')
path=root/('.credentials-'+secrets.token_hex(8))
fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
try:
    with os.fdopen(fd,'wb') as stream:
        os.fchown(stream.fileno(),0,gid);os.fchmod(stream.fileno(),0o640)
        stream.write(json.dumps(data).encode());stream.flush();os.fsync(stream.fileno())
    os.replace(path,root/'credentials.json')
finally:
    if path.exists():path.unlink()
print('Skills repository credential provisioned; no credential values logged.')
"""
    encoded = base64.b64encode(code.encode()).decode()
    command = (
        "sudo -n /opt/devpilot/venv/bin/python -c \"import base64;exec(base64.b64decode('"
        + encoded
        + "'))\""
    )
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "aliyun", command],
        input=json.dumps(secret).encode(),
        capture_output=True,
        timeout=30,
    )
    if result.returncode:
        raise ValueError("同步凭据配置失败，请先检查专用账号、目录和 SSH sudo 配置；未输出凭据")
    print("已将本机现有 Gitee 凭据安全配置给专用技能同步服务。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc) if isinstance(exc, ValueError) else "技能仓库凭据接入失败；未输出敏感内容")
        raise SystemExit(1) from None

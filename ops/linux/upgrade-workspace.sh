#!/usr/bin/env bash
# Runs only inside a root-owned, SHA256-verified release snapshot.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ ! -L "$src" && $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 ]] || exit 1
dest=/opt/kb-mcp
[[ ! -L "$dest" && -f "$dest/.kb-mcp-managed" && $(stat -c %u "$dest") == 0 ]] || exit 1
# Eval archives are read-only to the web service; uploads stay with agentops.
eval_root=/var/lib/kb-eval
[[ ! -L "$eval_root" ]] || exit 1
# Refuse unsupported runtime versions before stopping any service.
"$dest/venv/bin/python" - <<'PY'
import sys,importlib.metadata as m
assert sys.version_info >= (3,12)
for name,version in {'mcp':'2.3.0','starlette':'1.9.0','uvicorn':'0.54.0','jsonschema':'4.26.0','cryptography':'50.0.2','httpx':'0.28.1','PyYAML':'6.0.3'}.items():
    assert m.version(name)==version,(name,'runtime differs from tested dependency')
PY
backup="/var/backups/wen-ai-workspace-$(date +%Y%m%d-%H%M%S)"
install -d -m 700 "$backup/code"
secret_root=/var/lib/kb-ai-secrets
[[ ! -L "$secret_root" && ! -L "$secret_root/master.key" ]] || exit 1
[[ ! -f "$secret_root/master.key" ]] || install -m 600 "$secret_root/master.key" "$backup/ai-master.key"
install -d -o root -g kb-mcp -m 750 "$secret_root"
if [[ ! -e "$secret_root/master.key" ]]; then
    "$dest/venv/bin/python" - "$secret_root/master.key" <<'PY'
import os,sys
from cryptography.fernet import Fernet
fd=os.open(sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'wb') as stream:stream.write(Fernet.generate_key())
PY
fi
[[ -f "$secret_root/master.key" && $(stat -c %u "$secret_root/master.key") == 0 && $(stat -c %h "$secret_root/master.key") == 1 && $(stat -c %s "$secret_root/master.key") == 44 ]] || exit 1
chown root:kb-mcp "$secret_root/master.key"
chmod 640 "$secret_root/master.key"
setfacl -m u:agentops:rx "$secret_root"
setfacl -m u:agentops:r "$secret_root/master.key"
files=(server.py ai_worker.py ai_jobs.py kb.py admin_web.py admin_auth.py export_library.py index_tasks.py status_snapshot.py)
for file in "${files[@]}"; do [[ ! -e "$dest/$file" ]] || cp -a "$dest/$file" "$backup/code/$file"; done
[[ ! -L "$dest/wen_ai_workspace" ]] || exit 1
[[ ! -d "$dest/wen_ai_workspace" ]] || cp -a "$dest/wen_ai_workspace" "$backup/code/"
cp -a /etc/systemd/system/kb-ai.service "$backup/kb-ai.service"
if [[ -d "$eval_root" ]]; then
    tar -C /var/lib -czf "$backup/kb-eval.tar.gz" kb-eval
    getfacl -R -p "$eval_root" > "$backup/eval-acl.txt"
    [[ ! -f "$eval_root/bin/eval_archive.py" ]] || cp -a "$eval_root/bin/eval_archive.py" "$backup/eval_archive.py"
fi
dropin=/etc/systemd/system/kb-mcp.service.d/50-workspace.conf
[[ ! -f "$dropin" ]] || cp -a "$dropin" "$backup/50-workspace.conf"
indexing_dropin=/etc/systemd/system/kb-mcp.service.d/60-indexing.conf
[[ ! -f "$indexing_dropin" ]] || cp -a "$indexing_dropin" "$backup/60-indexing.conf"
ai_active=$(systemctl is-active kb-ai.service || true)
employee_active=$(systemctl is-active kb-employee.service || true)
skills_active=$(systemctl is-active kb-skills-sync.service || true)
proxy_control_active=$(systemctl is-active wen-proxy-control.service || true)
https_active=$(systemctl is-active kb-https.service || true)
https_changed=0
https_config=/etc/kb-https/Caddyfile
[[ ! -L "$https_config" && -f "$https_config" && $(stat -c %u "$https_config") == 0 ]] || exit 1
cp -a "$https_config" "$backup/Caddyfile"
[[ ! -L /etc/wen-knowledge-storage.json ]] || exit 1
[[ ! -e /etc/wen-knowledge-storage.json ]] || cp -a /etc/wen-knowledge-storage.json "$backup/company-storage.json"
crontab -u agentops -l > "$backup/agentops.cron" || [[ $? == 1 ]]
statusctl(){ runuser -u agentops -- env XDG_RUNTIME_DIR="/run/user/$(id -u agentops)" systemctl --user "$@"; }
timer_active=$(statusctl is-active kb-status-snapshot.timer || true)
personal_state=/var/lib/kb-mcp-export-23e8cdf2749b6f2f
[[ ! -L "$personal_state" ]] || exit 1
personal_state_existed=0
[[ ! -d "$personal_state" ]] || personal_state_existed=1
db=/var/lib/kb-ai-queue/jobs.sqlite3
rollback(){
    status=$?; trap - ERR
    systemctl stop kb-ai.service kb-mcp.service || true
    [[ "$skills_active" != active ]] || systemctl stop kb-skills-sync.service || true
    [[ "$employee_active" != active ]] || systemctl stop kb-employee.service || true
    for file in "${files[@]}"; do [[ ! -f "$backup/code/$file" ]] || cp -a "$backup/code/$file" "$dest/$file"; done
    # Keep the failed tree for diagnostics and restore the exact previous tree.
    if [[ -d "$dest/wen_ai_workspace" && ! -L "$dest/wen_ai_workspace" ]]; then mv -T "$dest/wen_ai_workspace" "$dest/.failed-package-$(basename "$backup")"; fi
    if [[ -d "$backup/code/wen_ai_workspace" ]]; then cp -a "$backup/code/wen_ai_workspace" "$dest/wen_ai_workspace"; fi
    cp -a "$backup/kb-ai.service" /etc/systemd/system/kb-ai.service
    if [[ -f "$backup/50-workspace.conf" ]]; then cp -a "$backup/50-workspace.conf" "$dropin"; else rm -f "$dropin"; fi
    if [[ -f "$backup/60-indexing.conf" ]]; then cp -a "$backup/60-indexing.conf" "$indexing_dropin"; else rm -f "$indexing_dropin"; fi
    # Restore database contents through SQLite, preserving pinned inode/ACL ownership.
    if [[ -f "$backup/jobs.sqlite3" ]]; then python3 - "$backup/jobs.sqlite3" "$db" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);target.execute('PRAGMA journal_mode=TRUNCATE');source.backup(target);target.close();source.close()
PY
    fi
    if [[ -f "$backup/admin.sqlite3" ]]; then python3 - "$backup/admin.sqlite3" /var/lib/kb-mcp/admin.sqlite3 <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
    fi
    for name in skills skills-outbox platform-content; do
        target=/var/lib/kb-mcp/$name.sqlite3
        [[ "$name" != skills-outbox ]] || target=/var/lib/kb-skills-outbox/outbox.sqlite3
        if [[ -f "$backup/$name.sqlite3" ]]; then python3 - "$backup/$name.sqlite3" "$target" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
        fi
    done
    if [[ -f "$backup/employees.sqlite3" ]]; then python3 - "$backup/employees.sqlite3" /var/lib/kb-employees/tasks.sqlite3 <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
    fi
    [[ ! -f "$backup/eval-acl.txt" ]] || setfacl --restore="$backup/eval-acl.txt"
    if [[ -f "$backup/eval_archive.py" ]]; then cp -a "$backup/eval_archive.py" "$eval_root/bin/eval_archive.py"; fi
    if [[ -d "$backup/inbox" ]]; then mv /var/lib/kb-mcp-inbox "$backup/failed-inbox"; cp -a "$backup/inbox" /var/lib/kb-mcp-inbox; fi
    # Root 侧 SQLite 备份/恢复会在 DELETE 日志模式下清掉 pinned journal，kb-mcp 启动前必须补回。
    if [[ -f /var/lib/kb-skills-outbox/outbox.sqlite3 && ! -e /var/lib/kb-skills-outbox/outbox.sqlite3-journal ]]; then
        install -o root -g kb-skills -m 660 /dev/null /var/lib/kb-skills-outbox/outbox.sqlite3-journal
    fi
    if [[ -f "$backup/company-storage.json" ]]; then cp -a "$backup/company-storage.json" /etc/wen-knowledge-storage.json; else rm -f /etc/wen-knowledge-storage.json; fi
    crontab -u agentops "$backup/agentops.cron" || true
    # Never delete retained state; remove only an empty directory created by this upgrade.
    [[ "$personal_state_existed" == 1 ]] || rmdir -- "$personal_state" 2>/dev/null || true
    systemctl daemon-reload; systemctl start kb-mcp.service || true
    [[ "$proxy_control_active" != active ]] || systemctl restart wen-proxy-control.service || true
    if [[ "$https_changed" == 1 ]]; then cp -a "$backup/Caddyfile" "$https_config"; [[ "$https_active" != active ]] || systemctl restart kb-https.service || true; fi
    [[ "$ai_active" != active ]] || systemctl start kb-ai.service || true
    [[ "$employee_active" != active ]] || systemctl start kb-employee.service || true
    [[ "$skills_active" != active ]] || systemctl start kb-skills-sync.service || true
    [[ "$timer_active" != active ]] || statusctl start kb-status-snapshot.timer || true
    systemctl is-active --quiet kb-mcp.service || echo 'WARNING: backend restoration needs administrator attention' >&2
    echo "Upgrade failed; restored previous release. Backup: $backup" >&2; exit "$status"
}
trap rollback ERR
python3 - "$https_config" <<'PY'
import os,pathlib,stat,sys,tempfile
p=pathlib.Path(sys.argv[1]);info=p.lstat()
if not stat.S_ISREG(info.st_mode) or info.st_uid!=0:raise ValueError('Invalid HTTPS configuration')
original=p.read_text();body=original;old='@known path / /mcp /healthz /admin /admin/* /api/admin/*'
if '/client/*' not in body or '/mcp/*' not in body:
    if body.count(old)!=1:raise ValueError('HTTPS route differs; review before changing')
    extra=(' /client/*' if '/client/*' not in body else '')+(' /mcp/*' if '/mcp/*' not in body else '')
    body=body.replace(old,old+extra)
before='    request_body {\n        max_size 768KB\n    }'
after='''    @skills_upload path /api/admin/skills/import /api/admin/skills/create /api/admin/skills/save
    request_body @skills_upload {
        max_size 42MB
    }
    @regular_request {
        not path /api/admin/skills/import /api/admin/skills/create /api/admin/skills/save
    }
    request_body @regular_request {
        max_size 768KB
    }'''
if '@skills_upload' not in body:
    if body.count(before)!=1:raise ValueError('HTTPS body limit differs; review before changing')
    body=body.replace(before,after)
if '@video_upload' in body:
    block='    @video_upload path /api/admin/videos/upload\n    request_body @video_upload {\n        max_size 2GB\n    }\n'
    if body.count(block)!=1:raise ValueError('HTTPS body limit differs; review before changing')
    body=body.replace(block,'')
    old_suffix=' /api/admin/videos/upload'
    if body.count(old_suffix)!=1:raise ValueError('HTTPS body limit differs; review before changing')
    body=body.replace(old_suffix,'')
if body!=original:
    fd,name=tempfile.mkstemp(prefix='.wen-routes-',dir=p.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            os.fchmod(stream.fileno(),stat.S_IMODE(info.st_mode));os.fchown(stream.fileno(),info.st_uid,info.st_gid)
            stream.write(body);stream.flush();os.fsync(stream.fileno())
        os.replace(name,p)
    finally:
        if os.path.exists(name):os.unlink(name)
PY
cmp -s "$backup/Caddyfile" "$https_config" || https_changed=1
"$dest/caddy" adapt --config "$https_config" --adapter caddyfile >/dev/null
[[ "$timer_active" != active ]] || statusctl stop kb-status-snapshot.timer kb-status-snapshot.service
systemctl stop kb-ai.service kb-mcp.service
[[ "$employee_active" != active ]] || systemctl stop kb-employee.service
[[ "$skills_active" != active ]] || systemctl stop kb-skills-sync.service
if [[ -f /var/lib/kb-employees/tasks.sqlite3 ]]; then
    [[ ! -L /var/lib/kb-employees/tasks.sqlite3 ]] || false
    python3 - /var/lib/kb-employees/tasks.sqlite3 "$backup/employees.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
fi
cp -a /var/lib/kb-mcp-inbox "$backup/inbox"
for name in skills skills-outbox platform-content; do
    source_db=/var/lib/kb-mcp/$name.sqlite3
    [[ "$name" != skills-outbox ]] || source_db=/var/lib/kb-skills-outbox/outbox.sqlite3
    if [[ -f "$source_db" ]]; then
        [[ ! -L "$source_db" && $(stat -c %h "$source_db") == 1 ]] || false
        python3 - "$source_db" "$backup/$name.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
    fi
done
# 同上：备份 skills-outbox 源库后补回 pinned journal，缺失会导致 kb-mcp 启动失败。
if [[ -f /var/lib/kb-skills-outbox/outbox.sqlite3 && ! -e /var/lib/kb-skills-outbox/outbox.sqlite3-journal ]]; then
    install -o root -g kb-skills -m 660 /dev/null /var/lib/kb-skills-outbox/outbox.sqlite3-journal
fi
python3 - "$backup/admin.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect('/var/lib/kb-mcp/admin.sqlite3');target=sqlite3.connect(sys.argv[1]);source.backup(target);target.close();source.close()
PY
install -d -o kb-mcp -g kb-mcp -m 2770 /var/lib/kb-mcp-inbox/中国旅游集团
setfacl -m u:agentops:rwx /var/lib/kb-mcp-inbox /var/lib/kb-mcp-inbox/中国旅游集团
setfacl -d -m u:agentops:rwx /var/lib/kb-mcp-inbox /var/lib/kb-mcp-inbox/中国旅游集团
python3 - "$src" <<'PY'
import os,pathlib,json,sys
sys.path.insert(0,sys.argv[1])
base=pathlib.Path('/var/lib/kb-mcp-inbox');dest=base/'中国旅游集团'
manifest=base/'.companies.json'
registered={'中国旅游集团'}
if manifest.exists():
    if manifest.is_symlink() or manifest.stat().st_size>65536:raise RuntimeError('Invalid company manifest')
    from wen_ai_workspace.knowledge.tenants import segment
    roster=json.loads(manifest.read_text())
    if not isinstance(roster,list) or len(roster)>20:raise RuntimeError('Invalid company manifest')
    registered.update(segment(row['name']) for row in roster)
for item in base.iterdir():
    if item.name in registered or item.name.startswith('.companies'):continue
    if item.name not in {'项目','共享知识','MCP收件箱'}:raise RuntimeError('Ambiguous legacy inbox entry; backed up, review before migration')
    if (dest/item.name).exists():raise RuntimeError('Legacy inbox collision; refusing migration')
    os.rename(item,dest/item.name)
PY
db=/var/lib/kb-ai-queue/jobs.sqlite3
python3 - "$db" "$backup/jobs.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);target.execute('PRAGMA journal_mode=TRUNCATE');source.backup(target);target.close();source.close()
PY
install -d -m 755 -o root -g root "$dest/wen_ai_workspace"
cp -r --no-preserve=ownership "$src/wen_ai_workspace/." "$dest/wen_ai_workspace/"
chown -R root:root "$dest/wen_ai_workspace"
find "$dest/wen_ai_workspace" -type d -exec chmod 755 {} +
find "$dest/wen_ai_workspace" -type f -exec chmod 644 {} +
for file in "${files[@]}"; do install -o root -g root -m 644 "$src/$file" "$dest/$file"; done
install -o root -g root -m 644 "$src/kb-ai.service" /etc/systemd/system/kb-ai.service
install -d -o root -g root -m 755 /etc/systemd/system/kb-mcp.service.d
install -o root -g root -m 644 "$src/kb-mcp-ai.conf" "$dropin"
# 索引队列 drop-in 仅首次安装：KB_INDEX_CONSUMER=0 出厂，seed/enqueue 后运维手动置 1。
[[ -f "$indexing_dropin" ]] || install -o root -g root -m 644 "$src/kb-mcp-indexing.conf" "$indexing_dropin"
install -d -o agentops -g agentops -m 750 "$eval_root" "$eval_root/runs" "$eval_root/inbox" "$eval_root/details" "$eval_root/details-inbox" "$eval_root/bin"
install -o agentops -g agentops -m 640 "$src/eval_archive.py" "$eval_root/bin/eval_archive.py"
[[ -z $(find -P "$eval_root" -type l -print -quit) ]] || false
find "$eval_root" -type d -exec chmod 750 {} + -exec setfacl -m u:kb-mcp:rx -m d:u:kb-mcp:rx {} +
find "$eval_root" -type f -exec chmod 640 {} + -exec setfacl -m u:kb-mcp:r {} +
KB_AI_REQUIRE_PINNED=1 PYTHONDONTWRITEBYTECODE=1 "$dest/venv/bin/python" - <<'PY'
import sys
sys.path.insert(0,'/opt/kb-mcp')
from wen_ai_workspace.ai.jobs import Jobs
queue=Jobs('/var/lib/kb-ai-queue')
s=queue.settings();assert s['provider'] in {'magpie','deepseek','zhipu','custom'} and s['magpie_model']
PY
for user in kb-mcp agentops; do
    runuser -u "$user" -- env KB_AI_REQUIRE_PINNED=1 PYTHONDONTWRITEBYTECODE=1 "$dest/venv/bin/python" - <<'PY'
import sys
sys.path.insert(0,'/opt/kb-mcp')
from wen_ai_workspace.ai.jobs import Jobs
assert Jobs('/var/lib/kb-ai-queue').worker_status() is not None
PY
done
PYTHONPATH="$dest" "$dest/venv/bin/python" -m wen_ai_workspace.knowledge.provision
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/kb-ai.service /etc/systemd/system/kb-mcp.service
systemctl start kb-mcp.service
curl -fsS --retry 10 --retry-delay 1 --retry-connrefused --max-time 5 http://127.0.0.1:18765/healthz
if [[ "$https_changed" == 1 && "$https_active" == active ]]; then systemctl restart kb-https.service; fi
started_after=$(python3 -c 'import time; print(time.time())')
systemctl start kb-ai.service
for attempt in {1..20}; do
    if systemctl is-active --quiet kb-ai.service && python3 - "$started_after" <<'PY'
import sqlite3,time,sys
db=sqlite3.connect('/var/lib/kb-ai-queue/jobs.sqlite3');row=db.execute('SELECT observed FROM worker WHERE id=1').fetchone()
raise SystemExit(0 if row and row[0]>float(sys.argv[1]) and time.time()-row[0]<15 else 1)
PY
    then
        if [[ "${WEN_ENABLE_SKILL_PUBLISH:-0}" == 1 ]]; then
            /bin/bash "$src/install-skills.sh" enable
        fi
        [[ "$employee_active" != active ]] || systemctl start kb-employee.service
        [[ "$skills_active" != active ]] || systemctl start kb-skills-sync.service
        [[ "$proxy_control_active" != active ]] || systemctl restart wen-proxy-control.service
        [[ "$timer_active" != active ]] || statusctl start kb-status-snapshot.timer
        echo; echo "Wen AI Workspace ready. Backup: $backup"; exit 0
    fi
    sleep 1
done
false

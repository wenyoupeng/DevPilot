#!/usr/bin/env bash
# Runs only inside a root-owned, SHA256-verified release snapshot.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ ! -L "$src" && $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 ]] || exit 1
dest=/opt/devpilot
[[ ! -L "$dest" && -f "$dest/.kb-mcp-managed" && $(stat -c %u "$dest") == 0 ]] || exit 1
SERVICE_USER="${DEVPILOT_SERVICE_USER:-}"
if [[ -z "$SERVICE_USER" ]]; then
    if getent passwd kb-mcp >/dev/null && ! getent passwd devpilot >/dev/null; then SERVICE_USER=kb-mcp; else SERVICE_USER=devpilot; fi
fi
export SERVICE_USER
ai_queue_root="${DEVPILOT_AI_QUEUE:-}"
if [[ -z "$ai_queue_root" ]]; then
    if [[ -d /var/lib/kb-ai-queue && ! -d /var/lib/devpilot/ai-queue ]]; then ai_queue_root=/var/lib/kb-ai-queue; else ai_queue_root=/var/lib/devpilot/ai-queue; fi
fi
export DEVPILOT_AI_QUEUE="$ai_queue_root"
configured_key="${DEVPILOT_AI_KEY_FILE:-${KB_AI_KEY_FILE:-}}"
if [[ -n "$configured_key" ]]; then
    secret_root="${configured_key%/*}"
elif [[ -e /var/lib/kb-ai-secrets/master.key && ! -e /var/lib/devpilot/ai-secrets/master.key ]]; then
    secret_root=/var/lib/kb-ai-secrets
else
    secret_root=/var/lib/devpilot/ai-secrets
fi
eval_root=/var/lib/devpilot/eval
if [[ -d /var/lib/kb-eval && ! -d "$eval_root" ]]; then eval_root=/var/lib/kb-eval; fi
skills_outbox=/var/lib/devpilot/skills-outbox
if [[ -d /var/lib/kb-skills-outbox && ! -d "$skills_outbox" ]]; then skills_outbox=/var/lib/kb-skills-outbox; fi
employee_queue=/var/lib/devpilot/employees
if [[ -d /var/lib/kb-employees && ! -d "$employee_queue" ]]; then employee_queue=/var/lib/kb-employees; fi
# Eval archives are read-only to the web service; uploads stay with agentops.
[[ ! -L "$eval_root" ]] || exit 1
# Refuse unsupported runtime versions before stopping any service.
"$dest/venv/bin/python" - <<'PY'
import sys,importlib.metadata as m
assert sys.version_info >= (3,12)
for name,version in {'mcp':'2.3.0','starlette':'1.9.0','uvicorn':'0.54.0','jsonschema':'4.26.0','cryptography':'50.0.2','httpx':'0.28.1','PyYAML':'6.0.3'}.items():
    assert m.version(name)==version,(name,'runtime differs from tested dependency')
PY
backup="/var/backups/devpilot-$(date +%Y%m%d-%H%M%S)"
install -d -m 700 "$backup/code"
[[ ! -L "$secret_root" && ! -L "$secret_root/master.key" ]] || exit 1
[[ ! -f "$secret_root/master.key" ]] || install -m 600 "$secret_root/master.key" "$backup/ai-master.key"
install -d -o root -g "$SERVICE_USER" -m 750 "$secret_root"
if [[ ! -e "$secret_root/master.key" ]]; then
    "$dest/venv/bin/python" - "$secret_root/master.key" <<'PY'
import os,sys
from cryptography.fernet import Fernet
fd=os.open(sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'wb') as stream:stream.write(Fernet.generate_key())
PY
fi
[[ -f "$secret_root/master.key" && $(stat -c %u "$secret_root/master.key") == 0 && $(stat -c %h "$secret_root/master.key") == 1 && $(stat -c %s "$secret_root/master.key") == 44 ]] || exit 1
chown root:"$SERVICE_USER" "$secret_root/master.key"
chmod 640 "$secret_root/master.key"
setfacl -m u:agentops:rx "$secret_root"
setfacl -m u:agentops:r "$secret_root/master.key"
files=(server.py ai_worker.py ai_jobs.py kb.py admin_web.py admin_auth.py export_library.py index_tasks.py status_snapshot.py)
for file in "${files[@]}"; do [[ ! -e "$dest/$file" ]] || cp -a "$dest/$file" "$backup/code/$file"; done
[[ ! -L "$dest/devpilot" ]] || exit 1
[[ ! -d "$dest/devpilot" ]] || cp -a "$dest/devpilot" "$backup/code/"
for unit in devpilot.service devpilot-ai.service devpilot-proxy-control.service devpilot-proxy-control.socket kb-mcp.service kb-ai.service wen-proxy-control.service wen-proxy-control.socket; do
    [[ ! -f "/etc/systemd/system/$unit" ]] || cp -a "/etc/systemd/system/$unit" "$backup/unit-$unit"
done
[[ ! -d /etc/systemd/system/kb-mcp.service.d ]] || cp -a /etc/systemd/system/kb-mcp.service.d "$backup/kb-mcp.service.d"
[[ ! -d /etc/systemd/system/kb-ai.service.d ]] || cp -a /etc/systemd/system/kb-ai.service.d "$backup/kb-ai.service.d"
[[ ! -d /etc/systemd/system/devpilot.service.d ]] || cp -a /etc/systemd/system/devpilot.service.d "$backup/devpilot.service.d"
[[ ! -d /etc/systemd/system/devpilot-ai.service.d ]] || cp -a /etc/systemd/system/devpilot-ai.service.d "$backup/devpilot-ai.service.d"
if [[ -d "$eval_root" ]]; then
    tar -C "$(dirname "$eval_root")" -czf "$backup/eval.tar.gz" "$(basename "$eval_root")"
    getfacl -R -p "$eval_root" > "$backup/eval-acl.txt"
    [[ ! -f "$eval_root/bin/eval_archive.py" ]] || cp -a "$eval_root/bin/eval_archive.py" "$backup/eval_archive.py"
fi
dropin=/etc/systemd/system/devpilot.service.d/50-workspace.conf
[[ ! -f "$dropin" ]] || cp -a "$dropin" "$backup/50-workspace.conf"
indexing_dropin=/etc/systemd/system/devpilot.service.d/60-indexing.conf
[[ ! -f "$indexing_dropin" ]] || cp -a "$indexing_dropin" "$backup/60-indexing.conf"
ai_active=inactive; if systemctl is-active --quiet devpilot-ai.service || systemctl is-active --quiet kb-ai.service; then ai_active=active; fi
employee_active=inactive; if systemctl is-active --quiet devpilot-employee.service || systemctl is-active --quiet kb-employee.service; then employee_active=active; fi
skills_active=inactive; if systemctl is-active --quiet devpilot-skills-sync.service || systemctl is-active --quiet kb-skills-sync.service; then skills_active=active; fi
proxy_control_active=inactive; if systemctl is-active --quiet devpilot-proxy-control.service || systemctl is-active --quiet wen-proxy-control.service; then proxy_control_active=active; fi
https_active=inactive; if systemctl is-active --quiet devpilot-https.service || systemctl is-active --quiet kb-https.service; then https_active=active; fi
restart_https() {
    if [[ -f /etc/systemd/system/devpilot-https.service ]]; then systemctl restart devpilot-https.service;
    elif [[ -f /etc/systemd/system/kb-https.service ]]; then systemctl restart kb-https.service; fi
}
https_changed=0
https_config=/etc/kb-https/Caddyfile
[[ ! -L "$https_config" && -f "$https_config" && $(stat -c %u "$https_config") == 0 ]] || exit 1
cp -a "$https_config" "$backup/Caddyfile"
[[ ! -L /etc/devpilot-storage.json ]] || exit 1
[[ ! -e /etc/devpilot-storage.json ]] || cp -a /etc/devpilot-storage.json "$backup/company-storage.json"
crontab -u agentops -l > "$backup/agentops.cron" || [[ $? == 1 ]]
statusctl(){ runuser -u agentops -- env XDG_RUNTIME_DIR="/run/user/$(id -u agentops)" systemctl --user "$@"; }
timer_active=$(statusctl is-active kb-status-snapshot.timer || true)
personal_state=/var/lib/devpilot/export-23e8cdf2749b6f2f
[[ ! -L "$personal_state" ]] || exit 1
personal_state_existed=0
[[ ! -d "$personal_state" ]] || personal_state_existed=1
db="$ai_queue_root/jobs.sqlite3"
rollback(){
    status=$?; trap - ERR
    systemctl stop devpilot-ai.service devpilot.service || true
    [[ "$skills_active" != active ]] || systemctl stop devpilot-skills-sync.service || true
    [[ "$employee_active" != active ]] || systemctl stop devpilot-employee.service || true
    for file in "${files[@]}"; do [[ ! -f "$backup/code/$file" ]] || cp -a "$backup/code/$file" "$dest/$file"; done
    # Keep the failed tree for diagnostics and restore the exact previous tree.
    if [[ -d "$dest/devpilot" && ! -L "$dest/devpilot" ]]; then mv -T "$dest/devpilot" "$dest/.failed-package-$(basename "$backup")"; fi
    if [[ -d "$backup/code/devpilot" ]]; then cp -a "$backup/code/devpilot" "$dest/devpilot"; fi
    for unit in devpilot.service devpilot-ai.service devpilot-proxy-control.service devpilot-proxy-control.socket kb-mcp.service kb-ai.service wen-proxy-control.service wen-proxy-control.socket; do
        rm -f "/etc/systemd/system/$unit"
        [[ ! -f "$backup/unit-$unit" ]] || cp -a "$backup/unit-$unit" "/etc/systemd/system/$unit"
    done
    rm -rf /etc/systemd/system/devpilot.service.d /etc/systemd/system/devpilot-ai.service.d /etc/systemd/system/kb-mcp.service.d /etc/systemd/system/kb-ai.service.d
    for dir in devpilot.service.d devpilot-ai.service.d kb-mcp.service.d kb-ai.service.d; do
        [[ ! -d "$backup/$dir" ]] || cp -a "$backup/$dir" "/etc/systemd/system/$dir"
    done
    if [[ -f "$backup/50-workspace.conf" ]]; then install -d -m 755 /etc/systemd/system/devpilot.service.d; cp -a "$backup/50-workspace.conf" "$dropin"; fi
    if [[ -f "$backup/60-indexing.conf" ]]; then install -d -m 755 /etc/systemd/system/devpilot.service.d; cp -a "$backup/60-indexing.conf" "$indexing_dropin"; fi
    # Restore database contents through SQLite, preserving pinned inode/ACL ownership.
    if [[ -f "$backup/jobs.sqlite3" ]]; then python3 - "$backup/jobs.sqlite3" "$db" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);target.execute('PRAGMA journal_mode=TRUNCATE');source.backup(target);target.close();source.close()
PY
    fi
    if [[ -f "$backup/admin.sqlite3" ]]; then python3 - "$backup/admin.sqlite3" /var/lib/devpilot/admin.sqlite3 <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
    fi
    for name in skills skills-outbox platform-content; do
        target=/var/lib/devpilot/$name.sqlite3
        [[ "$name" != skills-outbox ]] || target="$skills_outbox/outbox.sqlite3"
        if [[ -f "$backup/$name.sqlite3" ]]; then python3 - "$backup/$name.sqlite3" "$target" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
        fi
    done
    if [[ -f "$backup/employees.sqlite3" ]]; then python3 - "$backup/employees.sqlite3" "$employee_queue/tasks.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
    fi
    [[ ! -f "$backup/eval-acl.txt" ]] || setfacl --restore="$backup/eval-acl.txt"
    if [[ -f "$backup/eval_archive.py" ]]; then cp -a "$backup/eval_archive.py" "$eval_root/bin/eval_archive.py"; fi
    if [[ -d "$backup/inbox" ]]; then mv /var/lib/devpilot/inbox "$backup/failed-inbox"; cp -a "$backup/inbox" /var/lib/devpilot/inbox; fi
    # Root 侧 SQLite 备份/恢复会在 DELETE 日志模式下清掉 pinned journal，devpilot 启动前必须补回。
    if [[ -f "$skills_outbox/outbox.sqlite3" && ! -e "$skills_outbox/outbox.sqlite3-journal" ]]; then
        install -o root -g kb-skills -m 660 /dev/null "$skills_outbox/outbox.sqlite3-journal"
    fi
    if [[ -f "$backup/company-storage.json" ]]; then cp -a "$backup/company-storage.json" /etc/devpilot-storage.json; else rm -f /etc/devpilot-storage.json; fi
    crontab -u agentops "$backup/agentops.cron" || true
    # Never delete retained state; remove only an empty directory created by this upgrade.
    [[ "$personal_state_existed" == 1 ]] || rmdir -- "$personal_state" 2>/dev/null || true
    systemctl daemon-reload; if [[ -f /etc/systemd/system/devpilot.service ]]; then systemctl start devpilot.service || true; else systemctl start kb-mcp.service || true; fi
    [[ "$proxy_control_active" != active ]] || systemctl restart devpilot-proxy-control.service || true
    if [[ "$https_changed" == 1 ]]; then cp -a "$backup/Caddyfile" "$https_config"; [[ "$https_active" != active ]] || restart_https || true; fi
    [[ "$ai_active" != active ]] || { if [[ -f /etc/systemd/system/devpilot-ai.service ]]; then systemctl start devpilot-ai.service || true; else systemctl start kb-ai.service || true; fi; }
    [[ "$employee_active" != active ]] || systemctl start devpilot-employee.service || true
    [[ "$skills_active" != active ]] || systemctl start devpilot-skills-sync.service || true
    [[ "$timer_active" != active ]] || statusctl start kb-status-snapshot.timer || true
    systemctl is-active --quiet devpilot.service || echo 'WARNING: backend restoration needs administrator attention' >&2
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
    fd,name=tempfile.mkstemp(prefix='.devpilot-routes-',dir=p.parent)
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
systemctl stop devpilot-ai.service devpilot.service kb-ai.service kb-mcp.service 2>/dev/null || true
[[ "$employee_active" != active ]] || systemctl stop devpilot-employee.service kb-employee.service 2>/dev/null || true
[[ "$skills_active" != active ]] || systemctl stop devpilot-skills-sync.service kb-skills-sync.service 2>/dev/null || true
if [[ -f "$employee_queue/tasks.sqlite3" ]]; then
    [[ ! -L "$employee_queue/tasks.sqlite3" ]] || false
    python3 - "$employee_queue/tasks.sqlite3" "$backup/employees.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
fi
cp -a /var/lib/devpilot/inbox "$backup/inbox"
for name in skills skills-outbox platform-content; do
    source_db=/var/lib/devpilot/$name.sqlite3
    [[ "$name" != skills-outbox ]] || source_db="$skills_outbox/outbox.sqlite3"
    if [[ -f "$source_db" ]]; then
        [[ ! -L "$source_db" && $(stat -c %h "$source_db") == 1 ]] || false
        python3 - "$source_db" "$backup/$name.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);source.backup(target);target.close();source.close()
PY
    fi
done
# 同上：备份 skills-outbox 源库后补回 pinned journal，缺失会导致 devpilot 启动失败。
if [[ -f "$skills_outbox/outbox.sqlite3" && ! -e "$skills_outbox/outbox.sqlite3-journal" ]]; then
    install -o root -g kb-skills -m 660 /dev/null "$skills_outbox/outbox.sqlite3-journal"
fi
python3 - "$backup/admin.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect('/var/lib/devpilot/admin.sqlite3');target=sqlite3.connect(sys.argv[1]);source.backup(target);target.close();source.close()
PY
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 2770 /var/lib/devpilot/inbox/acme-travel
setfacl -m u:agentops:rwx /var/lib/devpilot/inbox /var/lib/devpilot/inbox/acme-travel
setfacl -d -m u:agentops:rwx /var/lib/devpilot/inbox /var/lib/devpilot/inbox/acme-travel
python3 - "$src" <<'PY'
import os,pathlib,json,sys
sys.path.insert(0,sys.argv[1])
base=pathlib.Path('/var/lib/devpilot/inbox');dest=base/'acme-travel'
manifest=base/'.companies.json'
registered={'acme-travel'}
if manifest.exists():
    if manifest.is_symlink() or manifest.stat().st_size>65536:raise RuntimeError('Invalid company manifest')
    from devpilot.knowledge.tenants import segment
    roster=json.loads(manifest.read_text())
    if not isinstance(roster,list) or len(roster)>20:raise RuntimeError('Invalid company manifest')
    registered.update(segment(row['name']) for row in roster)
for item in base.iterdir():
    if item.name in registered or item.name.startswith('.companies'):continue
    if item.name not in {'项目','共享知识','MCP收件箱'}:raise RuntimeError('Ambiguous legacy inbox entry; backed up, review before migration')
    if (dest/item.name).exists():raise RuntimeError('Legacy inbox collision; refusing migration')
    os.rename(item,dest/item.name)
PY
db="$ai_queue_root/jobs.sqlite3"
python3 - "$db" "$backup/jobs.sqlite3" <<'PY'
import sqlite3,sys
source=sqlite3.connect(sys.argv[1]);target=sqlite3.connect(sys.argv[2]);target.execute('PRAGMA journal_mode=TRUNCATE');source.backup(target);target.close();source.close()
PY
install -d -m 755 -o root -g root "$dest/devpilot"
cp -r --no-preserve=ownership "$src/devpilot/." "$dest/devpilot/"
chown -R root:root "$dest/devpilot"
find "$dest/devpilot" -type d -exec chmod 755 {} +
find "$dest/devpilot" -type f -exec chmod 644 {} +
for file in "${files[@]}"; do install -o root -g root -m 644 "$src/$file" "$dest/$file"; done
install -o root -g root -m 644 "$src/devpilot.service" /etc/systemd/system/devpilot.service
install -o root -g root -m 644 "$src/devpilot-ai.service" /etc/systemd/system/devpilot-ai.service
install -d -o root -g root -m 755 /etc/systemd/system/devpilot.service.d
legacy_dropins=/etc/systemd/system/kb-mcp.service.d
if [[ -d "$legacy_dropins" ]]; then
    for conf in "$legacy_dropins"/*.conf; do
        [[ -f "$conf" ]] || continue
        base=$(basename "$conf")
        [[ -e "/etc/systemd/system/devpilot.service.d/$base" ]] || cp -a "$conf" "/etc/systemd/system/devpilot.service.d/$base"
    done
fi
if [[ "$SERVICE_USER" != devpilot ]]; then
    printf '[Service]
User=%s
Group=%s
Environment=DEVPILOT_SERVICE_USER=%s
' "$SERVICE_USER" "$SERVICE_USER" "$SERVICE_USER" > /etc/systemd/system/devpilot.service.d/00-service-user.conf
    chmod 644 /etc/systemd/system/devpilot.service.d/00-service-user.conf
fi
install -o root -g root -m 644 "$src/devpilot-ai.conf" "$dropin"
if [[ "$ai_queue_root" != /var/lib/devpilot/ai-queue ]]; then
    sed -i "s#^Environment=DEVPILOT_AI_QUEUE=.*#Environment=DEVPILOT_AI_QUEUE=$ai_queue_root#" "$dropin"
    install -d -o root -g root -m 755 /etc/systemd/system/devpilot-ai.service.d
    printf '[Service]
Environment=DEVPILOT_AI_QUEUE=%s
' "$ai_queue_root" > /etc/systemd/system/devpilot-ai.service.d/10-data-paths.conf
    chmod 644 /etc/systemd/system/devpilot-ai.service.d/10-data-paths.conf
fi
# 索引队列 drop-in 仅首次安装：DEVPILOT_INDEX_CONSUMER=0 出厂，seed/enqueue 后运维手动置 1。
[[ -f "$indexing_dropin" ]] || install -o root -g root -m 644 "$src/devpilot-indexing.conf" "$indexing_dropin"
install -o root -g root -m 644 "$src/devpilot-proxy-control.service" /etc/systemd/system/devpilot-proxy-control.service
install -o root -g root -m 644 "$src/devpilot-proxy-control.socket" /etc/systemd/system/devpilot-proxy-control.socket
sed -i "s/^SocketGroup=.*/SocketGroup=$SERVICE_USER/" /etc/systemd/system/devpilot-proxy-control.socket
systemctl disable --now kb-ai.service kb-mcp.service wen-proxy-control.socket wen-proxy-control.service 2>/dev/null || true
rm -f /etc/systemd/system/kb-ai.service /etc/systemd/system/kb-mcp.service /etc/systemd/system/wen-proxy-control.socket /etc/systemd/system/wen-proxy-control.service
rm -rf /etc/systemd/system/kb-mcp.service.d
install -d -o agentops -g agentops -m 750 "$eval_root" "$eval_root/runs" "$eval_root/inbox" "$eval_root/details" "$eval_root/details-inbox" "$eval_root/bin"
install -o agentops -g agentops -m 640 "$src/eval_archive.py" "$eval_root/bin/eval_archive.py"
[[ -z $(find -P "$eval_root" -type l -print -quit) ]] || false
find "$eval_root" -type d -exec chmod 750 {} + -exec setfacl -m u:"$SERVICE_USER":rx -m d:u:"$SERVICE_USER":rx {} +
find "$eval_root" -type f -exec chmod 640 {} + -exec setfacl -m u:"$SERVICE_USER":r {} +
DEVPILOT_AI_REQUIRE_PINNED=1 PYTHONDONTWRITEBYTECODE=1 "$dest/venv/bin/python" - <<'PY'
import os,sys
sys.path.insert(0,'/opt/devpilot')
from devpilot.ai.jobs import Jobs
queue=Jobs(os.environ['DEVPILOT_AI_QUEUE'])
s=queue.settings();assert s['provider'] in {'magpie','deepseek','zhipu','custom'} and s['magpie_model']
PY
for user in "$SERVICE_USER" agentops; do
    runuser -u "$user" -- env DEVPILOT_AI_REQUIRE_PINNED=1 PYTHONDONTWRITEBYTECODE=1 "$dest/venv/bin/python" - <<'PY'
import os,sys
sys.path.insert(0,'/opt/devpilot')
from devpilot.ai.jobs import Jobs
assert Jobs(os.environ['DEVPILOT_AI_QUEUE']).worker_status() is not None
PY
done
PYTHONPATH="$dest" "$dest/venv/bin/python" -m devpilot.knowledge.provision
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/devpilot-ai.service /etc/systemd/system/devpilot.service
systemctl start devpilot.service
curl -fsS --retry 10 --retry-delay 1 --retry-connrefused --max-time 5 http://127.0.0.1:18765/healthz
if [[ "$https_changed" == 1 && "$https_active" == active ]]; then restart_https; fi
started_after=$(python3 -c 'import time; print(time.time())')
systemctl start devpilot-ai.service
for attempt in {1..20}; do
    if systemctl is-active --quiet devpilot-ai.service && python3 - "$started_after" <<'PY'
import os,sqlite3,time,sys
db=sqlite3.connect(os.environ['DEVPILOT_AI_QUEUE']+'/jobs.sqlite3');row=db.execute('SELECT observed FROM worker WHERE id=1').fetchone()
raise SystemExit(0 if row and row[0]>float(sys.argv[1]) and time.time()-row[0]<15 else 1)
PY
    then
        if [[ "${DEVPILOT_ENABLE_SKILL_PUBLISH:-${WEN_ENABLE_SKILL_PUBLISH:-0}}" == 1 ]]; then
            /bin/bash "$src/install-skills.sh" enable
        fi
        [[ "$employee_active" != active ]] || systemctl start devpilot-employee.service
        [[ "$skills_active" != active ]] || systemctl start devpilot-skills-sync.service
        [[ "$proxy_control_active" != active ]] || systemctl restart devpilot-proxy-control.service
        [[ "$timer_active" != active ]] || statusctl start kb-status-snapshot.timer
        echo; echo "DevPilot ready. Backup: $backup"; exit 0
    fi
    sleep 1
done
false

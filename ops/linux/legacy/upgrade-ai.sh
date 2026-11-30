#!/usr/bin/env bash
# Run only from the independently verified, root-owned snapshot launcher.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
dest=/opt/devpilot
[[ $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 && ! -L "$src" ]] || exit 1
[[ -f "$dest/.kb-mcp-managed" && ! -L "$dest" && $(stat -c %u "$dest") == 0 ]] || exit 1
files=(ai_jobs.py ai_worker.py server.py admin_web.py static/index.html static/app.js static/ai.js static/style.css)
for file in "${files[@]}" kb-ai.service; do
    [[ -f "$src/$file" && ! -L "$src/$file" ]] || { echo "Missing reviewed artifact: $file"; exit 1; }
done
backup="/var/backups/kb-mcp-ai-$(date +%Y%m%d-%H%M%S)"
install -d -m 700 "$backup"
for file in "${files[@]}"; do
    if [[ -f "$dest/$file" ]]; then
        mkdir -p "$backup/$(dirname "$file")"
        cp -a "$dest/$file" "$backup/$file"
    fi
done
dropin=/etc/systemd/system/kb-mcp.service.d/40-ai-jobs.conf
if [[ -f "$dropin" ]]; then cp -a "$dropin" "$backup/40-ai-jobs.conf"; fi
if [[ -f /etc/systemd/system/kb-ai.service ]]; then cp -a /etc/systemd/system/kb-ai.service "$backup/kb-ai.service"; fi
was_active=$(systemctl is-active kb-ai.service || true)
rollback() {
    status=$?
    trap - ERR
    systemctl stop kb-ai.service || true
    for file in "${files[@]}"; do
        if [[ -f "$backup/$file" ]]; then cp -a "$backup/$file" "$dest/$file"; fi
    done
    if [[ -f "$backup/40-ai-jobs.conf" ]]; then cp -a "$backup/40-ai-jobs.conf" "$dropin"; else rm -f "$dropin"; fi
    if [[ -f "$backup/kb-ai.service" ]]; then cp -a "$backup/kb-ai.service" /etc/systemd/system/kb-ai.service; else rm -f /etc/systemd/system/kb-ai.service; fi
    systemctl daemon-reload
    systemctl restart kb-mcp.service || true
    if [[ "$was_active" == active ]]; then systemctl start kb-ai.service || true; fi
    echo "AI upgrade failed; previous service restored. Backup: $backup" >&2
    exit "$status"
}
trap rollback ERR
systemctl stop kb-ai.service 2>/dev/null || true
install -d -m 755 -o root -g root "$dest/static"
for file in "${files[@]}"; do install -m 644 -o root -g root "$src/$file" "$dest/$file"; done
queue=/var/lib/kb-ai-queue
run=/var/lib/kb-ai-run
for path in "$queue" "$run"; do [[ ! -L "$path" ]] || false; done
if [[ -e "$queue" && ( ! -f "$queue/.managed" || -L "$queue/.managed" || $(stat -c %u "$queue/.managed") != 0 ) ]]; then echo 'Unmanaged queue directory'; false; fi
install -d -m 750 -o root -g kb-mcp "$queue"
setfacl -b -k "$queue"
touch "$queue/.managed"
chmod 600 "$queue/.managed"
setfacl -m u:agentops:rx "$queue"
# TRUNCATE journal is precreated and root-pinned. Neither public service nor worker
# may rename these files or redirect the other process into a private credential DB.
for file in "$queue/jobs.sqlite3" "$queue/jobs.sqlite3-journal"; do
    [[ ! -L "$file" && ( ! -e "$file" || -f "$file" ) ]] || false
done
PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import sys
sys.path.insert(0,'/opt/devpilot')
from ai_jobs import Jobs
Jobs('/var/lib/kb-ai-queue')
PY
touch "$queue/jobs.sqlite3-journal"
chown root:kb-mcp "$queue/jobs.sqlite3" "$queue/jobs.sqlite3-journal"
chmod 660 "$queue/jobs.sqlite3" "$queue/jobs.sqlite3-journal"
setfacl -b "$queue/jobs.sqlite3" "$queue/jobs.sqlite3-journal"
setfacl -m u:agentops:rw "$queue/jobs.sqlite3" "$queue/jobs.sqlite3-journal"
install -d -m 700 -o agentops -g agentops "$run"
install -m 644 -o root -g root "$src/kb-ai.service" /etc/systemd/system/kb-ai.service
install -d -m 755 /etc/systemd/system/kb-mcp.service.d
printf '[Service]\nEnvironment=KB_AI_QUEUE=/var/lib/kb-ai-queue\nEnvironment=KB_AI_REQUIRE_PINNED=1\nReadWritePaths=/var/lib/kb-ai-queue\n' > "$dropin"
chmod 644 "$dropin"
for user in kb-mcp agentops; do
    runuser -u "$user" -- env KB_AI_REQUIRE_PINNED=1 PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import sys
sys.path.insert(0,'/opt/devpilot')
from ai_jobs import Jobs
assert Jobs('/var/lib/kb-ai-queue').worker_status() is not None
print('Pinned AI queue permissions verified.')
PY
done
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/kb-ai.service
systemctl enable kb-ai.service
systemctl restart kb-mcp.service
curl -fsS --retry 10 --retry-delay 1 --retry-connrefused --max-time 10 http://127.0.0.1:18765/healthz
started_after=$(python3 -c 'import time; print(time.time())')
systemctl start kb-ai.service
for attempt in {1..15}; do
    if systemctl is-active --quiet kb-ai.service && python3 - "$started_after" <<'PY'
import sqlite3,time,sys
db=sqlite3.connect('/var/lib/kb-ai-queue/jobs.sqlite3')
row=db.execute('SELECT observed FROM worker WHERE id=1').fetchone()
raise SystemExit(0 if row and row[0]>float(sys.argv[1]) and time.time()-row[0]<10 else 1)
PY
    then echo; echo 'AI knowledge service ready: gpt-6-luna'; exit 0; fi
    sleep 1
done
echo 'Worker heartbeat missing; rolling back.' >&2
journalctl -u kb-ai.service -n 15 --no-pager || true
false

#!/usr/bin/env bash
# Run only through an existing administrator console: sudo bash bootstrap-root.sh
# Never changes SSH, passwords, sudo policy, or any firewall/security-group rule.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || { echo 'Run via sudo from your administrator console.' >&2; exit 1; }
src=/opt/devpilot/mcp-server
dest=/opt/devpilot
repo=/opt/devpilot/knowledge-base
notes="$repo/acme-travel"
[[ -d "$notes" && ! -L "$notes" && ! -L "$src" ]] || { echo 'Unexpected deployment paths'; exit 1; }
for folder in /opt/devpilot "$repo"; do
    [[ -d "$folder" && ! -L "$folder" ]] || { echo 'Unexpected knowledge ancestor'; exit 1; }
done
[[ -d "$src/venv" && ! -L "$src/venv" ]] || { echo 'Virtualenv root must be a real directory'; exit 1; }
[[ ! -L "$dest/venv" ]] || { echo 'Staged virtualenv root is a symlink'; exit 1; }
for file in kb.py server.py status_snapshot.py export_library.py Caddyfile kb-mcp.service kb-https.service auth.json dist/caddy; do
    [[ -f "$src/$file" && ! -L "$src/$file" ]] || { echo "Missing reviewed file: $file"; exit 1; }
done
printf '%s  %s\n' 678ade3bfc088749c81a681adc603333ee0bb023b6a6cfe3c0f58bef8ff854e9 "$src/dist/caddy" | sha256sum -c -
if [[ -L "$dest" ]] || [[ -e "$dest" && ! -f "$dest/.kb-mcp-managed" ]]; then
    echo 'Existing unmanaged destination; refusing to overwrite.' >&2; exit 1
fi
if [[ -e "$dest/.kb-mcp-managed" ]] && [[ $(stat -c %u "$dest") != 0 ]]; then
    echo 'Managed destination must be root-owned.' >&2; exit 1
fi
# The virtualenv may only symlink to its own files or Ubuntu's root-owned Python binary.
python3 - "$src/venv" <<'PY'
from pathlib import Path
import os
import sys
root=Path(sys.argv[1])
if root.is_symlink() or not root.is_dir(): raise SystemExit('Invalid virtualenv root')
base_python=Path('/usr/bin/python3').resolve(strict=True)
for p in root.rglob('*'):
    if p.is_symlink():
        resolved=p.resolve(strict=True)
        internal=resolved.is_relative_to(root) and not Path(os.readlink(p)).is_absolute()
        if not internal and resolved != base_python:
            raise SystemExit('Unexpected virtualenv symlink; review before privileged deployment')
PY
if [[ -f /etc/devpilot/auth.json ]] && ! cmp -s "$src/auth.json" /etc/devpilot/auth.json; then
    echo 'Existing credentials differ; refusing automatic rotation.' >&2; exit 1
fi
if ! command -v setfacl >/dev/null; then
    apt-get update
    apt-get install -y --no-install-recommends acl
fi
for service_user in kb-mcp kb-https; do
    if id "$service_user" >/dev/null 2>&1; then
        [[ -f "$dest/.kb-mcp-managed" ]] || { echo "Existing unowned service account: $service_user"; exit 1; }
        [[ $(id -u "$service_user") != 0 ]] || exit 1
        [[ $(getent passwd "$service_user" | cut -d: -f6) == "/var/lib/$service_user" ]] || exit 1
        [[ $(id -gn "$service_user") == "$service_user" ]] || exit 1
        [[ $(id -G "$service_user" | wc -w) == 1 ]] || { echo 'Unexpected supplementary groups'; exit 1; }
        [[ $(getent passwd "$service_user" | cut -d: -f7) == /usr/sbin/nologin ]] || {
            echo "Existing account needs review: $service_user"; exit 1;
        }
    else
        useradd --system --user-group --home-dir "/var/lib/$service_user" --shell /usr/sbin/nologin "$service_user"
    fi
done
install -d -m 755 -o root -g root "$dest"
touch "$dest/.kb-mcp-managed"
# Only reviewed application files are copied, never private source credentials or test data.
cp -a "$src/venv" "$dest/"
[[ -d "$dest/venv" && ! -L "$dest/venv" ]] || { echo 'Invalid copied virtualenv root'; exit 1; }
# Revalidate the copied tree: a source symlink may have changed while it was staged.
python3 - "$dest/venv" <<'PY'
from pathlib import Path
import os
import sys
root=Path(sys.argv[1])
if root.is_symlink() or not root.is_dir(): raise SystemExit('Invalid copied virtualenv root')
base_python=Path('/usr/bin/python3').resolve(strict=True)
for p in root.rglob('*'):
    if p.is_symlink():
        resolved=p.resolve(strict=True)
        internal=resolved.is_relative_to(root) and not Path(os.readlink(p)).is_absolute()
        if not internal and resolved != base_python:
            raise SystemExit('Unexpected symlink in staged virtualenv')
PY
install -m 644 "$src/kb.py" "$src/server.py" "$src/status_snapshot.py" "$src/export_library.py" "$dest/"
install -m 755 "$src/dist/caddy" "$dest/caddy"
printf '%s  %s\n' 678ade3bfc088749c81a681adc603333ee0bb023b6a6cfe3c0f58bef8ff854e9 "$dest/caddy" | sha256sum -c -
chown -R root:root "$dest"
find -P "$dest" -type d -exec chmod 755 {} +
find -P "$dest" -type f -exec chmod u=rwX,go=rX {} +
chmod 755 "$dest/caddy"
if find -P "$dest" -type f -perm /022 | grep -q .; then echo 'Writable deployed artifact detected'; exit 1; fi
install -d -m 700 -o kb-mcp -g kb-mcp /var/lib/devpilot
install -d -m 700 -o kb-https -g kb-https /var/lib/kb-https
install -d -m 750 -o root -g kb-mcp /etc/devpilot
install -d -m 750 -o root -g kb-https /etc/kb-https
install -m 640 -o root -g kb-mcp "$src/auth.json" /etc/devpilot/auth.json
install -m 640 -o root -g kb-https "$src/Caddyfile" /etc/kb-https/Caddyfile
install -d -m 2750 -o agentops -g kb-mcp /var/lib/devpilot-status /var/lib/devpilot/library
install -d -m 2770 -o agentops -g kb-mcp /var/lib/devpilot-status/indexing
# agentops(UMask=0027) 与 kb-mcp(UMask=0077) 共享写任务库与 -wal/-shm，需默认 ACL 兜底。
setfacl -m u:agentops:rwX,u:kb-mcp:rwX -m d:u:agentops:rwX -m d:u:kb-mcp:rwX /var/lib/devpilot-status/indexing
install -d -m 2750 -o agentops -g kb-mcp /var/lib/devpilot/library/acme-travel
install -d -m 700 -o agentops -g agentops /var/lib/devpilot/export
install -d -m 2700 -o kb-mcp -g kb-mcp /var/lib/devpilot/inbox
# ACL is confined to an empty, dedicated queue. NO access to the original repository is granted.
setfacl -m u:agentops:rwx,d:u:agentops:rwx /var/lib/devpilot/inbox
install -m 644 "$src/kb-mcp.service" "$src/kb-https.service" /etc/systemd/system/
install -d -m 700 -o agentops -g agentops /home/agentops/.config/systemd/user
cat > /home/agentops/.config/systemd/user/kb-status-snapshot.service <<'UNIT'
[Unit]
Description=Local Git status snapshot for private MCP
[Service]
Type=oneshot
Environment=KB_STATUS_FILE=/var/lib/devpilot-status/sync.json
Environment=KB_INDEX_TASK_DB=/var/lib/devpilot-status/indexing/index-tasks.sqlite3
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/python3 /opt/devpilot/status_snapshot.py
ExecStart=/usr/bin/python3 /opt/devpilot/export_library.py
UMask=0027
UNIT
cat > /home/agentops/.config/systemd/user/kb-status-snapshot.timer <<'UNIT'
[Unit]
Description=Refresh private MCP local Git status each minute
[Timer]
OnBootSec=30
OnUnitActiveSec=60
AccuracySec=5
Persistent=true
[Install]
WantedBy=timers.target
UNIT
chown agentops:agentops /home/agentops/.config/systemd/user/kb-status-snapshot.{service,timer}
agent_uid=$(id -u agentops)
as_agent() { runuser -u agentops -- env XDG_RUNTIME_DIR="/run/user/$agent_uid" "$@"; }
as_agent systemctl --user stop kb-mcp-preview.service 2>/dev/null || true
as_agent systemctl --user daemon-reload
as_agent systemctl --user enable --now kb-status-snapshot.timer
as_agent systemctl --user start kb-status-snapshot.service
# Caddy validation checks configuration without issuing/installing a certificate.
runuser -u kb-https -- env HOME=/var/lib/kb-https XDG_DATA_HOME=/var/lib/kb-https/data XDG_CONFIG_HOME=/var/lib/kb-https/config \
    "$dest/caddy" validate --config /etc/kb-https/Caddyfile --adapter caddyfile
systemctl daemon-reload
systemctl enable kb-mcp.service kb-https.service
systemctl restart kb-mcp.service
curl -fsS --retry 10 --retry-delay 1 --retry-connrefused --max-time 10 http://127.0.0.1:18765/healthz
systemctl restart kb-https.service
echo
echo 'Backend and HTTPS services started. Certificate issuance still needs public TCP 443 reachability.'
echo 'No firewall, SSH, sudo or password settings were changed.'
echo 'Endpoint to verify: https://demo.example.com/mcp'

#!/usr/bin/env bash
# Run from the existing administrator console. Does not change SSH or firewall rules.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || { echo 'Administrator console required'; exit 1; }
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
dest=/opt/devpilot
[[ $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 && ! -L "$src" ]] || {
    echo 'Use the verified root-owned snapshot launcher; never execute mutable staging files directly.'; exit 1;
}
[[ -f "$dest/.kb-mcp-managed" && ! -L "$dest" && $(stat -c %u "$dest") == 0 ]] || exit 1
files=(admin_auth.py admin_web.py server.py static/index.html static/style.css static/app.js Caddyfile initial-admin.json)
for file in "${files[@]}"; do
    [[ -f "$src/$file" && ! -L "$src/$file" ]] || { echo "Invalid source: $file"; exit 1; }
done
[[ -d "$src/static" && ! -L "$src/static" ]] || exit 1
backup="/var/backups/kb-mcp-admin-$(date +%Y%m%d-%H%M%S)"
install -d -m 700 "$backup"
cp -a "$dest/server.py" /etc/kb-https/Caddyfile "$backup/"
for file in admin_auth.py admin_web.py; do
    if [[ -f "$dest/$file" ]]; then cp -a "$dest/$file" "$backup/"; fi
done
if [[ -d "$dest/static" ]]; then cp -a "$dest/static" "$backup/"; fi
dropin=/etc/systemd/system/kb-mcp.service.d/30-password-auth.conf
if [[ -f "$dropin" ]]; then cp -a "$dropin" "$backup/30-password-auth.conf"; fi
rollback() {
    status=$?
    trap - ERR
    cp -a "$backup/server.py" "$dest/server.py"
    cp -a "$backup/Caddyfile" /etc/kb-https/Caddyfile
    for file in admin_auth.py admin_web.py; do
        if [[ -f "$backup/$file" ]]; then cp -a "$backup/$file" "$dest/$file"; fi
    done
    if [[ -d "$backup/static" ]]; then cp -a "$backup/static/." "$dest/static/"; fi
    if [[ -f "$backup/30-password-auth.conf" ]]; then cp -a "$backup/30-password-auth.conf" "$dropin"; else rm -f "$dropin"; fi
    systemctl daemon-reload
    systemctl restart kb-mcp.service kb-https.service || true
    echo "Upgrade failed; previous application restored. Backup: $backup" >&2
    exit "$status"
}
trap rollback ERR
install -d -m 755 -o root -g root "$dest/static"
for file in "${files[@]}"; do
    case "$file" in
        Caddyfile|initial-admin.json) continue ;;
    esac
    install -m 644 -o root -g root "$src/$file" "$dest/$file"
done
install -m 640 -o root -g kb-https "$src/Caddyfile" /etc/kb-https/Caddyfile
install -m 640 -o root -g kb-mcp "$src/initial-admin.json" /etc/devpilot/initial-admin.json
trap 'rm -f /etc/devpilot/initial-admin.json' EXIT
# Password is already a salted scrypt hash. No plaintext password is passed or stored.
runuser -u kb-mcp -- env PYTHONDONTWRITEBYTECODE=1 "$dest/venv/bin/python" - <<'PY'
import sys,json,re,time
sys.path.insert(0,'/opt/devpilot')
from admin_auth import AuthStore
store=AuthStore('/var/lib/devpilot','/etc/devpilot/auth.json')
if not store.configured():
    with open('/etc/devpilot/initial-admin.json') as f: data=json.load(f)
    if not re.fullmatch(r'[a-z0-9_.-]{3,48}', data['username']): raise SystemExit('Invalid initial account')
    if not re.fullmatch(r'scrypt\$32768\$8\$3\$[A-Za-z0-9+/=]{24}\$[A-Za-z0-9+/=]{44}',data['hash']): raise SystemExit('Invalid password hash')
    with store.db() as db:
        db.execute('INSERT INTO users(username,password,role,created) VALUES(?,?,?,?)',
                   (data['username'],data['hash'],'admin',time.time()))
    store.audit(data['username'],'account_initialized',True)
    print('Initial administrator created (hashed password only).')
else:
    print('Existing accounts preserved; initial password was not reapplied.')
PY
runuser -u kb-https -- env HOME=/var/lib/kb-https XDG_DATA_HOME=/var/lib/kb-https/data XDG_CONFIG_HOME=/var/lib/kb-https/config \
    "$dest/caddy" validate --config /etc/kb-https/Caddyfile --adapter caddyfile
install -d -m 755 /etc/systemd/system/kb-mcp.service.d
printf '[Service]\nEnvironment=KB_LEGACY_BEARER=0\n' > "$dropin"
chmod 644 "$dropin"
systemctl daemon-reload
if [[ "$(systemctl show kb-mcp.service -p Environment --value)" == *'KB_LEGACY_BEARER=1'* ]]; then
    echo 'Conflicting legacy authentication override; upgrade stopped.' >&2
    false
fi
systemctl restart kb-mcp.service
curl -fsS --retry 10 --retry-delay 1 --retry-connrefused --max-time 10 http://127.0.0.1:18765/healthz
systemctl restart kb-https.service
echo
echo 'Admin dashboard is ready: https://demo.example.com/admin/'
echo 'MCP now requires account/password (HTTPS Basic). Old Bearer tokens are rejected.'
echo 'Existing certificate, certificate proxy, SSH and knowledge sync settings preserved.'
echo "Previous application backup: $backup"

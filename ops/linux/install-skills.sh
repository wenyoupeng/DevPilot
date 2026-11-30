#!/usr/bin/env bash
# Root installer; never accepts package paths, remote URLs or credentials from HTTP.
set -euo pipefail
[[ $(id -u) == 0 ]] || { echo 'Run as root' >&2; exit 1; }
mode=${1:-prepare}
[[ "$mode" == prepare || "$mode" == enable ]] || exit 2
release_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
runtime=/opt/devpilot/venv/bin/python
SERVICE_USER="${DEVPILOT_SERVICE_USER:-}"
if [[ -z "$SERVICE_USER" ]]; then
    if getent passwd kb-mcp >/dev/null && ! getent passwd devpilot >/dev/null; then SERVICE_USER=kb-mcp; else SERVICE_USER=devpilot; fi
fi
skills_root=/var/lib/devpilot/skills-sync
skills_outbox=/var/lib/devpilot/skills-outbox
if [[ -d /var/lib/kb-skills-sync && ! -d "$skills_root" ]]; then skills_root=/var/lib/kb-skills-sync; fi
if [[ -d /var/lib/kb-skills-outbox && ! -d "$skills_outbox" ]]; then skills_outbox=/var/lib/kb-skills-outbox; fi
if [[ "$mode" == enable ]]; then
    systemctl daemon-reload
    if [[ -f /etc/kb-skills-sync/credentials.json ]]; then
        [[ ! -L /etc/kb-skills-sync/credentials.json && $(stat -c %u /etc/kb-skills-sync/credentials.json) == 0 && $(stat -c %h /etc/kb-skills-sync/credentials.json) == 1 && $(stat -c %a /etc/kb-skills-sync/credentials.json) == 640 && $(stat -c %G /etc/kb-skills-sync/credentials.json) == kb-skills-sync ]] || { echo 'Unsafe skills credential permissions' >&2; exit 1; }
        "$runtime" - <<'PY'
import json
with open('/etc/kb-skills-sync/credentials.json') as stream:
    value=json.load(stream)
assert all(isinstance(value.get(k),str) and 0<len(value[k])<8192 and '\n' not in value[k] and '\r' not in value[k] for k in ('username','password'))
PY
        systemd-analyze verify /etc/systemd/system/devpilot-skills-sync.service
        systemctl restart devpilot.service devpilot-ai.service
        systemctl enable --now devpilot-skills-sync.service
        systemctl disable --now kb-skills-sync.service 2>/dev/null || true
        rm -f /etc/systemd/system/kb-skills-sync.service
        for check in 1 2 3; do
            sleep 1
            systemctl is-active --quiet devpilot-skills-sync.service || { echo 'Skills sync startup verification failed' >&2; exit 1; }
        done
    else
        echo 'Skills prepared but not enabled: configure the private repository credential, then run enable.' >&2
        exit 3
    fi
    exit 0
fi
getent group kb-skills >/dev/null || groupadd --system kb-skills
getent group kb-skills-sync >/dev/null || groupadd --system kb-skills-sync
id kb-skills-sync >/dev/null 2>&1 || useradd --system --gid kb-skills-sync --home-dir "$skills_root" --shell /usr/sbin/nologin kb-skills-sync
usermod -a -G kb-skills,kb-skills-sync kb-skills-sync
usermod -a -G kb-skills "$SERVICE_USER"
for target in "$skills_root" "$skills_outbox" /etc/kb-skills-sync; do
    [[ ! -L "$target" ]] || exit 1
done
install -d -o kb-skills-sync -g kb-skills -m 700 "$skills_root"
install -d -o root -g kb-skills -m 750 "$skills_outbox"
install -d -o root -g kb-skills-sync -m 750 /etc/kb-skills-sync
"$runtime" -m pip install --disable-pip-version-check 'PyYAML==6.0.3'
DEVPILOT_SKILLS_REQUIRE_PINNED=0 DEVPILOT_SKILLS_OUTBOX="$skills_outbox" PYTHONPATH="$release_dir" "$runtime" - <<'PY'
from devpilot.skills.store import Outbox
Outbox()
PY
for target in "$skills_outbox/outbox.sqlite3" "$skills_outbox/outbox.sqlite3-journal"; do
    [[ -f "$target" && ! -L "$target" && $(stat -c %h "$target") == 1 ]] || exit 1
    chown root:kb-skills "$target"
    chmod 660 "$target"
done
cat > /etc/kb-skills-sync/credential-helper.py <<'PY'
#!/usr/bin/python3
"""Only answer Git credential get for the approved repository; never log secrets."""
import json,sys,os,stat
if len(sys.argv)!=2 or sys.argv[1]!='get':
    raise SystemExit(0)
data=dict(line.rstrip('\n').split('=',1) for line in sys.stdin if '=' in line)
if data.get('protocol')!='https' or data.get('host')!='gitee.com' or data.get('path')!='acme/devpilot-skills.git':
    raise SystemExit(0)
fd=os.open('/etc/kb-skills-sync/credentials.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
with os.fdopen(fd) as stream:
    info=os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o640 or info.st_size>16384:
        raise SystemExit(1)
    secret=json.load(stream)
for field in ('username','password'):
    value=secret.get(field)
    if not isinstance(value,str) or not value or '\n' in value or '\r' in value:
        raise SystemExit(1)
    print(field+'='+value)
print()
PY
cat > /etc/kb-skills-sync/gitconfig <<'CONF'
[credential]
    helper =
    helper = !/usr/bin/python3 /etc/kb-skills-sync/credential-helper.py
    useHttpPath = true
CONF
chown root:kb-skills-sync /etc/kb-skills-sync/credential-helper.py /etc/kb-skills-sync/gitconfig
chmod 640 /etc/kb-skills-sync/credential-helper.py /etc/kb-skills-sync/gitconfig
install -o root -g root -m 644 "$release_dir/devpilot-skills-sync.service" /etc/systemd/system/devpilot-skills-sync.service
sed -i "s#^Environment=DEVPILOT_SKILLS_SYNC_ROOT=.*#Environment=DEVPILOT_SKILLS_SYNC_ROOT=$skills_root#;s#^Environment=DEVPILOT_SKILLS_OUTBOX=.*#Environment=DEVPILOT_SKILLS_OUTBOX=$skills_outbox#" /etc/systemd/system/devpilot-skills-sync.service
install -d -m 755 /etc/systemd/system/devpilot.service.d /etc/systemd/system/devpilot-ai.service.d
cat > /etc/systemd/system/devpilot.service.d/70-skills.conf <<CONF
[Service]
Environment=DEVPILOT_SKILLS_OUTBOX=$skills_outbox
Environment=DEVPILOT_SKILLS_REQUIRE_PINNED=1
ReadWritePaths=$skills_outbox
InaccessiblePaths=$skills_root /etc/kb-skills-sync
CONF
cat > /etc/systemd/system/devpilot-ai.service.d/70-skills.conf <<CONF
[Service]
InaccessiblePaths=$skills_root $skills_outbox /etc/kb-skills-sync
CONF
systemctl daemon-reload
echo 'Skills state and isolated sync service prepared; repository credentials are never part of the release.'

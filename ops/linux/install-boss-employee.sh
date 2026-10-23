#!/usr/bin/env bash
# Run from an administrator-verified local release. No Git operations.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ ! -L "$src" && $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 ]] || exit 1
if [[ "${1:-prepare}" == enable ]]; then
    [[ -f "$src/kb-employee.service" && ! -L "$src/kb-employee.service" && $(stat -c %u "$src/kb-employee.service") == 0 && $(stat -c %a "$src/kb-employee.service") == 600 ]] || exit 1
    install -o root -g root -m 644 "$src/kb-employee.service" /etc/systemd/system/kb-employee.service
    runuser -u kb-mcp -- env PYTHONPATH=/opt/kb-mcp PYTHONDONTWRITEBYTECODE=1 /opt/kb-mcp/venv/bin/python -c 'from wen_ai_workspace.employees.store import Tasks; Tasks()'
    systemctl daemon-reload
    systemd-analyze verify /etc/systemd/system/kb-employee.service
    systemctl enable kb-employee.service
    systemctl restart kb-employee.service
    exit 0
fi
for path in /opt/kb-employees /var/lib/kb-employees /var/lib/kb-employee-run; do [[ ! -L "$path" ]] || exit 1; done
getent passwd kb-employee >/dev/null || useradd --system --home-dir /var/lib/kb-employee-run --shell /usr/sbin/nologin --gid kb-mcp kb-employee
install -d -o root -g root -m 755 /opt/kb-employees
install -d -o root -g kb-mcp -m 2770 /var/lib/kb-employees
install -d -o kb-employee -g kb-mcp -m 700 /var/lib/kb-employee-run
if [[ ! -x /opt/kb-employees/venv/bin/pip ]]; then
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3-venv ca-certificates
    python3 -m venv /opt/kb-employees/venv
fi
/opt/kb-employees/venv/bin/pip install --disable-pip-version-check --index-url https://pypi.org/simple --proxy http://127.0.0.1:17890 'playwright==1.64.0' 'httpx==0.28.1'
/opt/kb-employees/venv/bin/python -m playwright install-deps chromium
HTTPS_PROXY=http://127.0.0.1:17890 HTTP_PROXY=http://127.0.0.1:17890 PLAYWRIGHT_BROWSERS_PATH=/opt/kb-employees/browsers /opt/kb-employees/venv/bin/python -m playwright install chromium
# Keep Chromium's sandbox enabled on Ubuntu; permit user namespaces only for the root-owned binaries.
# Both the headless shell and the full chromium binary are allowed: the worker prefers the full
# binary in new-headless mode because the headless shell announces itself to the site.
for browser in /opt/kb-employees/browsers/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell \
               /opt/kb-employees/browsers/chromium-1248/chrome-linux/chrome; do
    [[ ! -f "$browser" || -L "$browser" ]] && continue
    [[ $(stat -c %u "$browser") == 0 ]] || exit 1
done
if [[ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns && $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns) == 1 ]]; then
    [[ ! -L /etc/apparmor.d/wen-employee-chromium ]] || exit 1
    cat > /etc/apparmor.d/wen-employee-chromium <<'ARMOR'
abi <abi/4.0>,
include <tunables/global>
profile wen-employee-chromium /opt/kb-employees/browsers/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell flags=(unconfined) {
  userns,
}
profile wen-employee-chromium-full /opt/kb-employees/browsers/chromium-1248/chrome-linux/chrome flags=(unconfined) {
  userns,
}
ARMOR
    chmod 644 /etc/apparmor.d/wen-employee-chromium
    apparmor_parser -r /etc/apparmor.d/wen-employee-chromium
fi
install -d -o root -g root -m 755 /etc/systemd/system/kb-mcp.service.d
cat > /etc/systemd/system/kb-mcp.service.d/60-employees.conf <<'CONF'
[Service]
Environment=KB_EMPLOYEE_QUEUE=/var/lib/kb-employees
ReadWritePaths=/var/lib/kb-employees
InaccessiblePaths=/var/lib/kb-employee-run
CONF
chmod 644 /etc/systemd/system/kb-mcp.service.d/60-employees.conf
echo 'Employee runtime prepared; install the reviewed service after the application upgrade.'

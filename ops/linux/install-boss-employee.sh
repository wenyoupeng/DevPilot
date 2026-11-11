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
# chrome_sandbox needs the setuid bit; playwright's download does not always preserve it and
# without it the full binary falls back to the headless shell, which BOSS detects instantly.
shopt -s nullglob
for browser in /opt/kb-employees/browsers/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell \
               /opt/kb-employees/browsers/chromium-*/chrome-linux*/chrome; do
    [[ -L "$browser" ]] && continue
    [[ $(stat -c %u "$browser") == 0 ]] || exit 1
done
for helper in /opt/kb-employees/browsers/chromium-*/chrome-linux*/chrome_sandbox; do
    [[ -L "$helper" ]] && continue
    chown root:root "$helper"
    chmod 4755 "$helper"
done
if [[ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns && $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns) == 1 ]]; then
    [[ ! -L /etc/apparmor.d/wen-employee-chromium ]] || exit 1
    cat > /etc/apparmor.d/wen-employee-chromium <<'ARMOR'
abi <abi/4.0>,
include <tunables/global>
profile wen-employee-chromium /opt/kb-employees/browsers/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell flags=(unconfined) {
  userns,
}
profile wen-employee-chromium-full /opt/kb-employees/browsers/chromium-*/chrome-linux*/chrome flags=(unconfined) {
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
# Inference inbox: the only storage shared by the employee (producer) and kb-ai (consumer).
# It holds prompts/schemas/results only; AI credentials stay in kb-ai's own directories.
[[ ! -L /var/lib/kb-inference ]] || exit 1
getent group kb-inference >/dev/null || groupadd --system kb-inference
install -d -o root -g kb-inference -m 2770 /var/lib/kb-inference
[[ -e /var/lib/kb-inference/requests.sqlite3 ]] || install -o root -g kb-inference -m 660 /dev/null /var/lib/kb-inference/requests.sqlite3
[[ ! -L /var/lib/kb-inference/requests.sqlite3 ]] || exit 1
install -d -o root -g root -m 755 /etc/systemd/system/kb-ai.service.d
cat > /etc/systemd/system/kb-ai.service.d/60-inference.conf <<'CONF'
[Service]
SupplementaryGroups=kb-inference
Environment=KB_INFERENCE_INBOX=/var/lib/kb-inference
Environment=KB_INFERENCE_COMPANIES=个人项目
ReadWritePaths=/var/lib/kb-inference
CONF
chmod 644 /etc/systemd/system/kb-ai.service.d/60-inference.conf
# The admin console submits engine connectivity probes through the same inbox;
# kb-mcp needs group membership and a writable-path exception to reach it.
install -d -o root -g root -m 755 /etc/systemd/system/kb-mcp.service.d
cat > /etc/systemd/system/kb-mcp.service.d/60-inference.conf <<'CONF'
[Service]
SupplementaryGroups=kb-inference
ReadWritePaths=/var/lib/kb-inference
CONF
chmod 644 /etc/systemd/system/kb-mcp.service.d/60-inference.conf
echo 'Employee runtime prepared; install the reviewed service after the application upgrade.'

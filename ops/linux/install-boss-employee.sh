#!/usr/bin/env bash
# Run from an administrator-verified local release. No Git operations.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ ! -L "$src" && $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 ]] || exit 1
SERVICE_USER="${DEVPILOT_SERVICE_USER:-}"
if [[ -z "$SERVICE_USER" ]]; then
    if getent passwd kb-mcp >/dev/null && ! getent passwd devpilot >/dev/null; then SERVICE_USER=kb-mcp; else SERVICE_USER=devpilot; fi
fi
employee_root=/opt/devpilot-employees
employee_queue=/var/lib/devpilot/employees
employee_run=/var/lib/devpilot/employee-run
if [[ -d /var/lib/kb-employees && ! -d "$employee_queue" ]]; then employee_queue=/var/lib/kb-employees; fi
if [[ -d /var/lib/kb-employee-run && ! -d "$employee_run" ]]; then employee_run=/var/lib/kb-employee-run; fi
if [[ -d /opt/kb-employees && ! -d "$employee_root" ]]; then employee_root=/opt/kb-employees; fi
inference_inbox=/var/lib/devpilot/inference
if [[ -d /var/lib/kb-inference && ! -d "$inference_inbox" ]]; then inference_inbox=/var/lib/kb-inference; fi
export DEVPILOT_EMPLOYEE_QUEUE="$employee_queue" DEVPILOT_EMPLOYEE_RUN="$employee_run" DEVPILOT_INFERENCE_INBOX="$inference_inbox"
if [[ "${1:-prepare}" == enable ]]; then
    [[ -f "$src/devpilot-employee.service" && ! -L "$src/devpilot-employee.service" && $(stat -c %u "$src/devpilot-employee.service") == 0 && $(stat -c %a "$src/devpilot-employee.service") == 600 ]] || exit 1
    install -o root -g root -m 644 "$src/devpilot-employee.service" /etc/systemd/system/devpilot-employee.service
    sed -i "s#^Environment=DEVPILOT_EMPLOYEE_QUEUE=.*#Environment=DEVPILOT_EMPLOYEE_QUEUE=$employee_queue#;s#^Environment=DEVPILOT_EMPLOYEE_RUN=.*#Environment=DEVPILOT_EMPLOYEE_RUN=$employee_run#;s#^Environment=DEVPILOT_INFERENCE_INBOX=.*#Environment=DEVPILOT_INFERENCE_INBOX=$inference_inbox#;s#^Environment=PLAYWRIGHT_BROWSERS_PATH=.*#Environment=PLAYWRIGHT_BROWSERS_PATH=$employee_root/browsers#;s#^ExecStart=.*#ExecStart=$employee_root/venv/bin/python -m devpilot.employees.worker#" /etc/systemd/system/devpilot-employee.service
    runuser -u "$SERVICE_USER" -- env DEVPILOT_EMPLOYEE_QUEUE="$employee_queue" PYTHONPATH=/opt/devpilot PYTHONDONTWRITEBYTECODE=1 /opt/devpilot/venv/bin/python -c 'from devpilot.employees.store import Tasks; Tasks()'
    systemctl daemon-reload
    systemd-analyze verify /etc/systemd/system/devpilot-employee.service
    systemctl enable devpilot-employee.service
    systemctl restart devpilot-employee.service
    systemctl disable --now kb-employee.service 2>/dev/null || true
    rm -f /etc/systemd/system/kb-employee.service
    systemctl daemon-reload
    exit 0
fi
for path in "$employee_root" "$employee_queue" "$employee_run"; do [[ ! -L "$path" ]] || exit 1; done
getent passwd kb-employee >/dev/null || useradd --system --home-dir "$employee_run" --shell /usr/sbin/nologin --gid "$SERVICE_USER" kb-employee
install -d -o root -g root -m 755 "$employee_root"
install -d -o root -g "$SERVICE_USER" -m 2770 "$employee_queue"
install -d -o kb-employee -g "$SERVICE_USER" -m 700 "$employee_run"
if [[ ! -x ${employee_root}/venv/bin/pip ]]; then
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3-venv ca-certificates
    python3 -m venv ${employee_root}/venv
fi
${employee_root}/venv/bin/pip install --disable-pip-version-check --index-url https://pypi.org/simple --proxy http://127.0.0.1:17890 'playwright==1.64.0' 'httpx==0.28.1'
${employee_root}/venv/bin/python -m playwright install-deps chromium
HTTPS_PROXY=http://127.0.0.1:17890 HTTP_PROXY=http://127.0.0.1:17890 PLAYWRIGHT_BROWSERS_PATH=${employee_root}/browsers ${employee_root}/venv/bin/python -m playwright install chromium
# Keep Chromium's sandbox enabled on Ubuntu; permit user namespaces only for the root-owned binaries.
# Both the headless shell and the full chromium binary are allowed: the worker prefers the full
# binary in new-headless mode because the headless shell announces itself to the site.
# chrome_sandbox needs the setuid bit; playwright's download does not always preserve it and
# without it the full binary falls back to the headless shell, which BOSS detects instantly.
shopt -s nullglob
for browser in ${employee_root}/browsers/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell \
               ${employee_root}/browsers/chromium-*/chrome-linux*/chrome; do
    [[ -L "$browser" ]] && continue
    [[ $(stat -c %u "$browser") == 0 ]] || exit 1
done
for helper in ${employee_root}/browsers/chromium-*/chrome-linux*/chrome_sandbox; do
    [[ -L "$helper" ]] && continue
    chown root:root "$helper"
    chmod 4755 "$helper"
done
if [[ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns && $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns) == 1 ]]; then
    [[ ! -L /etc/apparmor.d/devpilot-employee-chromium ]] || exit 1
    cat > /etc/apparmor.d/devpilot-employee-chromium <<ARMOR
abi <abi/4.0>,
include <tunables/global>
profile devpilot-employee-chromium ${employee_root}/browsers/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell flags=(unconfined) {
  userns,
}
profile devpilot-employee-chromium-full ${employee_root}/browsers/chromium-*/chrome-linux*/chrome flags=(unconfined) {
  userns,
}
ARMOR
    chmod 644 /etc/apparmor.d/devpilot-employee-chromium
    apparmor_parser -r /etc/apparmor.d/devpilot-employee-chromium
    rm -f /etc/apparmor.d/wen-employee-chromium
fi
install -d -o root -g root -m 755 /etc/systemd/system/devpilot.service.d
cat > /etc/systemd/system/devpilot.service.d/60-employees.conf <<CONF
[Service]
Environment=DEVPILOT_EMPLOYEE_QUEUE=$employee_queue
ReadWritePaths=$employee_queue
InaccessiblePaths=$employee_run
CONF
chmod 644 /etc/systemd/system/devpilot.service.d/60-employees.conf
# Inference inbox: the only storage shared by the employee (producer) and devpilot-ai (consumer).
# It holds prompts/schemas/results only; AI credentials stay in kb-ai's own directories.
[[ ! -L "$inference_inbox" ]] || exit 1
getent group kb-inference >/dev/null || groupadd --system kb-inference
install -d -o root -g kb-inference -m 2770 "$inference_inbox"
[[ -e ${inference_inbox}/requests.sqlite3 ]] || install -o root -g kb-inference -m 660 /dev/null ${inference_inbox}/requests.sqlite3
[[ ! -L ${inference_inbox}/requests.sqlite3 ]] || exit 1
install -d -o root -g root -m 755 /etc/systemd/system/devpilot-ai.service.d
cat > /etc/systemd/system/devpilot-ai.service.d/60-inference.conf <<CONF
[Service]
SupplementaryGroups=kb-inference
Environment=DEVPILOT_INFERENCE_INBOX=$inference_inbox
Environment=DEVPILOT_INFERENCE_COMPANIES=personal
ReadWritePaths=$inference_inbox
CONF
chmod 644 /etc/systemd/system/devpilot-ai.service.d/60-inference.conf
# The admin console submits engine connectivity probes through the same inbox;
# the backend needs group membership and a writable-path exception to reach it.
install -d -o root -g root -m 755 /etc/systemd/system/devpilot.service.d
cat > /etc/systemd/system/devpilot.service.d/60-inference.conf <<CONF
[Service]
SupplementaryGroups=kb-inference
ReadWritePaths=$inference_inbox
CONF
chmod 644 /etc/systemd/system/devpilot.service.d/60-inference.conf
echo 'Employee runtime prepared; install the reviewed service after the application upgrade.'

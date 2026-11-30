#!/usr/bin/env bash
# Run only from a root-owned, SHA256-verified release snapshot.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ ! -L "$src" && $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 ]] || exit 1
[[ -f /opt/devpilot/.kb-mcp-managed && ! -L /opt/devpilot ]] || exit 1
SERVICE_USER="${DEVPILOT_SERVICE_USER:-}"
if [[ -z "$SERVICE_USER" ]]; then
    if getent passwd kb-mcp >/dev/null && ! getent passwd devpilot >/dev/null; then SERVICE_USER=kb-mcp; else SERVICE_USER=devpilot; fi
fi
install -o root -g root -m 644 "$src/devpilot-proxy-control.service" /etc/systemd/system/devpilot-proxy-control.service
install -o root -g root -m 644 "$src/devpilot-proxy-control.socket" /etc/systemd/system/devpilot-proxy-control.socket
sed -i "s/^SocketGroup=.*/SocketGroup=$SERVICE_USER/" /etc/systemd/system/devpilot-proxy-control.socket
if [[ "$SERVICE_USER" != devpilot ]]; then
    install -d -o root -g root -m 755 /etc/systemd/system/devpilot-proxy-control.service.d
    printf '[Service]
Environment=DEVPILOT_SERVICE_USER=%s
' "$SERVICE_USER" > /etc/systemd/system/devpilot-proxy-control.service.d/10-service-user.conf
    chmod 644 /etc/systemd/system/devpilot-proxy-control.service.d/10-service-user.conf
fi
systemctl daemon-reload
systemctl enable --now devpilot-proxy-control.socket
systemctl is-active --quiet devpilot-proxy-control.socket
systemctl try-restart devpilot-proxy-control.service
systemctl disable --now wen-proxy-control.socket wen-proxy-control.service 2>/dev/null || true
rm -f /etc/systemd/system/wen-proxy-control.socket /etc/systemd/system/wen-proxy-control.service
systemctl daemon-reload
printf '%s\n' 'Proxy control socket ready.'

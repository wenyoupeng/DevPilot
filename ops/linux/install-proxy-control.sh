#!/usr/bin/env bash
# Run only from a root-owned, SHA256-verified release snapshot.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ ! -L "$src" && $(stat -c %u "$src") == 0 && $(stat -c %a "$src") == 700 ]] || exit 1
[[ -f /opt/kb-mcp/.kb-mcp-managed && ! -L /opt/kb-mcp ]] || exit 1
install -o root -g root -m 644 "$src/wen-proxy-control.service" /etc/systemd/system/wen-proxy-control.service
install -o root -g root -m 644 "$src/wen-proxy-control.socket" /etc/systemd/system/wen-proxy-control.socket
systemctl daemon-reload
systemctl enable --now wen-proxy-control.socket
systemctl is-active --quiet wen-proxy-control.socket
systemctl try-restart wen-proxy-control.service
printf '%s\n' 'Proxy control socket ready.'

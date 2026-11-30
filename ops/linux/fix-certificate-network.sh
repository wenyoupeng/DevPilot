#!/usr/bin/env bash
# Only the HTTPS service's outbound HTTPS requests use the existing local proxy.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || { echo 'Run through the existing administrator console with sudo.'; exit 1; }
if [[ -f /etc/systemd/system/kb-https.service && ! -f /etc/systemd/system/devpilot-https.service ]]; then
    https_unit=kb-https.service
else
    https_unit=devpilot-https.service
fi
folder="/etc/systemd/system/${https_unit}.d"
install -d -m 755 -o root -g root "$folder"
target="$folder/20-certificate-network.conf"
if [[ -f "$target" ]]; then cp -p "$target" "$target.before-$(date +%Y%m%d%H%M%S)"; fi
cat > "$target" <<'UNIT'
[Service]
Environment=HTTPS_PROXY=http://127.0.0.1:17890
Environment=NO_PROXY=localhost,127.0.0.1,::1,demo.example.com
UNIT
chown root:root "$target"
chmod 644 "$target"
systemctl daemon-reload
systemctl restart "$https_unit"
echo 'Certificate service now uses the local proxy; backend/SSH/global routing are unchanged.'
for attempt in $(seq 1 15); do
    if curl --noproxy '*' --connect-to demo.example.com:443:127.0.0.1:443 \
        --connect-timeout 2 --max-time 4 -fsS https://demo.example.com/healthz >/dev/null 2>&1; then
        echo 'Trusted IP HTTPS certificate is ready.'
        exit 0
    fi
    sleep 2
done
echo 'Certificate still pending. Recent HTTPS service diagnostics:'
journalctl -u "$https_unit" -n 25 --no-pager

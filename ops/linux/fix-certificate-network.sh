#!/usr/bin/env bash
# Only the HTTPS service's outbound HTTPS requests use the existing local proxy.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || { echo 'Run through the existing administrator console with sudo.'; exit 1; }
folder=/etc/systemd/system/kb-https.service.d
install -d -m 755 -o root -g root "$folder"
target="$folder/20-certificate-network.conf"
if [[ -f "$target" ]]; then cp -p "$target" "$target.before-$(date +%Y%m%d%H%M%S)"; fi
cat > "$target" <<'UNIT'
[Service]
Environment=HTTPS_PROXY=http://127.0.0.1:17890
Environment=NO_PROXY=localhost,127.0.0.1,::1,39.105.127.172
UNIT
chown root:root "$target"
chmod 644 "$target"
systemctl daemon-reload
systemctl restart kb-https.service
echo 'Certificate service now uses the local proxy; backend/SSH/global routing are unchanged.'
for attempt in $(seq 1 15); do
    if curl --noproxy '*' --connect-to 39.105.127.172:443:127.0.0.1:443 \
        --connect-timeout 2 --max-time 4 -fsS https://39.105.127.172/healthz >/dev/null 2>&1; then
        echo 'Trusted IP HTTPS certificate is ready.'
        exit 0
    fi
    sleep 2
done
echo 'Certificate still pending. Recent HTTPS service diagnostics:'
journalctl -u kb-https.service -n 25 --no-pager

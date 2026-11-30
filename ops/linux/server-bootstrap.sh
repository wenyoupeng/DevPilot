#!/usr/bin/env bash
set -euo pipefail
# Run from a verified administrator session: sudo bash server-bootstrap.sh
# Contains only the Windows public key, never the private key.
[[ $(id -u) == 0 ]] || { echo 'Run through your existing administrator account with sudo, or a root console.' >&2; exit 1; }
pub='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDEVPILOTEXAMPLEKEYMATERIAL000000000000 devpilot@example.invalid'
if ! id agentops >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash agentops
fi
[[ $(id -u agentops) != 0 ]] || { echo 'Refusing UID 0 account.' >&2; exit 1; }
home=$(getent passwd agentops | cut -d: -f6)
[[ "$home" == /* && "$home" != / && -d "$home" && ! -L "$home" ]] || { echo 'Unexpected home directory.' >&2; exit 1; }
group=$(id -gn agentops)
[[ ! -L "$home/.ssh" && ! -L "$home/.ssh/authorized_keys" ]] || { echo 'Refusing symlink in SSH paths.' >&2; exit 1; }
install -d -m 700 -o agentops -g "$group" "$home/.ssh"
auth="$home/.ssh/authorized_keys"
[[ ! -e "$auth" || -f "$auth" ]] || { echo 'authorized_keys is not a regular file.' >&2; exit 1; }
touch "$auth"
chown agentops:"$group" "$auth"
chmod 600 "$auth"
if ! grep -qxF "$pub" "$auth"; then
  printf '\n%s\n' "$pub" >> "$auth"
fi
if [[ ! -e /opt/devpilot && ! -L /opt/devpilot ]]; then
  install -d -m 750 -o agentops -g "$group" /opt/devpilot
fi
[[ -d /opt/devpilot && ! -L /opt/devpilot ]] || { echo 'Unexpected /opt/devpilot path.' >&2; exit 1; }
if ! runuser -u agentops -- test -w /opt/devpilot || ! runuser -u agentops -- test -r /opt/devpilot || ! runuser -u agentops -- test -x /opt/devpilot; then
  command -v setfacl >/dev/null || { echo 'Existing directory needs reviewed access permissions; no ownership was changed.' >&2; exit 1; }
  setfacl -m u:agentops:rwx /opt/devpilot
  setfacl -d -m u:agentops:rwx /opt/devpilot
fi
runuser -u agentops -- bash -c 'set -e; p=$(mktemp /opt/devpilot/.ssh-setup-check.XXXXXX); trap '\''rm -f -- "$p"'\'' EXIT; printf "ok\n" > "$p"; test "$(cat "$p")" = ok'
if command -v restorecon >/dev/null; then restorecon -R "$home/.ssh"; fi
cat /etc/os-release
id agentops
echo 'Bootstrap completed; SSH authentication still requires two separate client tests.'

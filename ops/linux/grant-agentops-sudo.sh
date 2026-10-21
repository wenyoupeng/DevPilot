#!/usr/bin/env bash
# Owner explicitly authorized FULL passwordless administrator access on 2026-10-21.
# Run only from the independently SHA256-verified, root-owned temporary copy.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $# == 0 && $(id -u) == 0 ]] || exit 1
script=$(readlink -f -- "${BASH_SOURCE[0]}")
[[ ! -L "${BASH_SOURCE[0]}" && $(stat -c %u "$script") == 0 && $(stat -c %a "$(dirname "$script")") == 700 ]] || exit 1
[[ $(id -u agentops) != 0 ]] || exit 1
directory=/etc/sudoers.d
target=$directory/90-agentops-workspace-admin
marker='# Managed by wen-ai-workspace: owner-authorized full administrator access.'
[[ -d "$directory" && ! -L "$directory" && $(stat -c %u "$directory") == 0 ]] || exit 1
directory_mode=$(stat -c %a "$directory")
(( (8#$directory_mode & 022) == 0 )) || exit 1
[[ ! -L "$target" ]] || exit 1
# Never replace a policy created by an administrator or a different installer.
if [[ -e "$target" ]]; then
    [[ -f "$target" && $(stat -c %u "$target") == 0 ]] || exit 1
    [[ $(head -n 1 "$target") == "$marker" ]] || { echo 'Existing unmanaged sudo policy; refusing replacement.' >&2; exit 1; }
fi
/usr/sbin/visudo -c
work=$(mktemp -d /var/tmp/wen-sudo-policy.XXXXXX)
chmod 700 "$work"
had_policy=0
if [[ -f "$target" ]]; then cp -a "$target" "$work/previous"; had_policy=1; fi
changed=0
cleanup(){
    result=$?
    trap - EXIT
    set +e
    rollback_ok=1
    if [[ $result != 0 && $changed == 1 ]]; then
        if [[ $had_policy == 1 ]]; then
            install -o root -g root -m 0440 "$work/previous" "$target" || rollback_ok=0
        else
            rm -f -- "$target" || rollback_ok=0
        fi
        /usr/sbin/visudo -c || rollback_ok=0
        if [[ $rollback_ok == 0 ]]; then
            echo "CRITICAL: sudo rollback needs administrator attention. Policy: $target; preserved backup: $work" >&2
            exit "$result"
        fi
    fi
    rm -f -- "$work/policy" "$work/previous" || echo "Temporary policy cleanup failed: $work" >&2
    rmdir "$work" || echo "Temporary directory retained: $work" >&2
    exit "$result"
}
trap cleanup EXIT
printf '%s\n%s\n' "$marker" 'agentops ALL=(ALL:ALL) NOPASSWD: ALL' > "$work/policy"
chmod 0440 "$work/policy"
/usr/sbin/visudo -cf "$work/policy"
changed=1
install -o root -g root -m 0440 "$work/policy" "$target"
/usr/sbin/visudo -c
# Test a NEW agentops process; do not rely on an administrator's cached sudo ticket.
runuser -u agentops -- /usr/bin/sudo -n /usr/bin/test "$(runuser -u agentops -- /usr/bin/sudo -n /usr/bin/id -u)" = 0
echo 'Full passwordless sudo is ready for agentops.'

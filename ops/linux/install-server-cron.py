"""Install only the named user's managed cron block, preserving other entries."""

import os
import re
import subprocess
import time
from pathlib import Path

if time.strftime("%z") != "+0800":
    raise SystemExit("Server timezone is not UTC+08:00; review the requested 03:00 schedule first.")
state = Path.home() / ".local/state/DevPilotKnowledgeSync"
state.mkdir(parents=True, exist_ok=True, mode=0o700)
os.chmod(state, 0o700)
previous = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
if previous.returncode not in (0, 1):
    raise SystemExit("Unable to read existing user crontab.")
text = previous.stdout if previous.returncode == 0 else ""
begin, end = "# BEGIN DEVPILOT_SYNC", "# END DEVPILOT_SYNC"
legacy_begin, legacy_end = "# BEGIN WEN_KB_SYNC", "# END WEN_KB_SYNC"
if (
    any(text.count(a) != text.count(b) for a, b in ((begin, end), (legacy_begin, legacy_end)))
    or text.count(begin) + text.count(legacy_begin) > 1
):
    raise SystemExit("Unexpected existing managed cron markers; refusing replacement.")
text = re.sub(r"(?m)^# BEGIN DEVPILOT_SYNC\n.*?^# END DEVPILOT_SYNC\n?", "", text, flags=re.S)
text = re.sub(r"(?m)^# BEGIN WEN_KB_SYNC\n.*?^# END WEN_KB_SYNC\n?", "", text, flags=re.S)
command = "/usr/bin/python3 /opt/devpilot/knowledge-base/.kb-sync/sync.py"
block = (
    begin
    + "\n# Daily 03:00 Asia/Shanghai (server UTC+08:00)\n0 3 * * * "
    + command
    + " >> "
    + str(state / "cron.log")
    + " 2>&1\n"
    + end
    + "\n"
)
updated = text.rstrip() + ("\n\n" if text.strip() else "") + block
subprocess.run(["crontab", "-"], input=updated, text=True, check=True)
print(block)

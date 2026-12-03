"""Update only devpilot_kb. Password input remains in memory; header stored in user environment."""

import base64
import contextlib
import ctypes
import datetime
import getpass
import importlib
import json
import os
import re
import shutil
import sys
import tomllib
from pathlib import Path

if os.name != "nt":
    raise SystemExit("This credential migration only runs on Windows.")
winreg = importlib.import_module("winreg")

if "--stdin" in sys.argv:
    credential = json.load(sys.stdin)
    username, password = credential["username"], credential["password"]
else:
    username = input("MCP username: ").strip()
    password = getpass.getpass("MCP password (hidden): ")
if not re.fullmatch(r"[a-z0-9_.-]{3,48}", username) or not 12 <= len(password) <= 128:
    raise SystemExit("Invalid account or password length; nothing changed.")
header = "Basic " + base64.b64encode((username + ":" + password).encode()).decode()
stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
target = Path.home() / ".codex/config.toml"
text = target.read_text(encoding="utf-8-sig")
before = tomllib.loads(text)
block = """[mcp_servers.devpilot_kb]
url = "https://demo.example.com/mcp"
env_http_headers = { Authorization = "DEVPILOT_MCP_AUTH" }
startup_timeout_sec = 30
tool_timeout_sec = 60
"""
modern = re.search(r"(?ms)^\[mcp_servers\.devpilot_kb\]\s*\n.*?(?=^\[|\Z)", text)
legacy = re.search(r"(?ms)^\[mcp_servers\.wen_kb\]\s*\n.*?(?=^\[|\Z)", text)
if modern:
    candidate = text[: modern.start()] + block + "\n" + text[modern.end() :]
elif legacy:
    candidate = text[: legacy.start()] + block + "\n" + text[legacy.end() :]
else:
    raise SystemExit(
        "Expected exactly one existing devpilot_kb or legacy wen_kb entry; nothing changed."
    )
after = tomllib.loads(candidate)
if modern:
    old = before["mcp_servers"].pop("devpilot_kb")
    after["mcp_servers"].pop("devpilot_kb")
else:
    old = before["mcp_servers"].pop("wen_kb")
    after["mcp_servers"].pop("devpilot_kb")
if before != after:
    raise SystemExit("Unexpected unrelated config change; stopped.")
cursor = Path.home() / ".cursor/mcp.json"
cdata = json.loads(cursor.read_text(encoding="utf-8-sig")) if cursor.exists() else {}
servers = cdata.setdefault("mcpServers", {})
servers["devpilot_kb"] = {
    "url": "https://demo.example.com/mcp",
    "headers": {"Authorization": "${env:DEVPILOT_MCP_AUTH}"},
}
legacy_cursor = servers.get("wen_kb")
if (
    isinstance(legacy_cursor, dict)
    and legacy_cursor.get("url", "").split("?")[0] == "https://demo.example.com/mcp"
):
    servers.pop("wen_kb", None)
shutil.copy2(target, target.with_name("config.before-password-mcp-" + stamp + ".toml"))
if cursor.exists():
    shutil.copy2(cursor, cursor.with_name("mcp.before-password-mcp-" + stamp + ".json"))
with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
    winreg.SetValueEx(key, "DEVPILOT_MCP_AUTH", 0, winreg.REG_SZ, header)
    with contextlib.suppress(FileNotFoundError):
        winreg.DeleteValue(key, "WEN_KB_MCP_AUTH")
target.write_text(candidate, encoding="utf-8")
cursor.parent.mkdir(parents=True, exist_ok=True)
cursor.write_text(json.dumps(cdata, ensure_ascii=False, indent=2), encoding="utf-8")
windll_name = "windll"
notify = getattr(ctypes, windll_name).user32.SendMessageTimeoutW
notify.argtypes = [
    ctypes.c_void_p,
    ctypes.c_uint,
    ctypes.c_size_t,
    ctypes.c_wchar_p,
    ctypes.c_uint,
    ctypes.c_uint,
    ctypes.POINTER(ctypes.c_size_t),
]
result = ctypes.c_size_t()
notify(0xFFFF, 0x1A, 0, "Environment", 2, 5000, ctypes.byref(result))
print(
    "Codex/Cursor devpilot_kb updated for account/password. Other servers preserved. Restart clients to reload credentials."
)

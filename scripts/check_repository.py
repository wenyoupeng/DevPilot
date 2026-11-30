"""Fail closed on prohibited tracked files, credential formats and private deployment identifiers."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DENIED = {
    "auth.json",
    "credentials.toml",
    "initial-admin.json",
    "client-secrets.json",
    "root-command.txt",
}
PATTERNS = [
    rb"-----BEGIN (?:OPENSSH|RSA|EC|DSA|PRIVATE|ENCRYPTED)[^\r\n]*PRIVATE KEY-----",
    rb"\bkbm_[A-Za-z0-9_-]{8,}",
    rb"\b(?:sk-proj-|ghp_|github_pat_)[A-Za-z0-9_-]{20,}",
    rb"\bAKIA[0-9A-Z]{16}",
    rb"Bearer\s+[A-Za-z0-9._~+/=-]{20,}",
    rb"https?://[^\s/:@]+:[^\s/@]+@",
    rb"https?://[^\s/]+/s/[a-f0-9]{24,}",
    rb"scrypt\$32768\$8\$3\$[A-Za-z0-9+/=]{24}\$[A-Za-z0-9+/=]{44}",
]

PRIVATE_LITERALS = [
    b"wen" + b"155",
    b"wen" + b"_youpeng",
    ("温有" + "鹏").encode(),
    ("中国" + "旅游集团").encode(),
    ("个人" + "项目").encode(),
    b"39.105." + b"127.172",
    b"10.213." + b"0.",
    b"order" + b"3.0",
    b"order" + b"33",
    b"order" + b"3db",
    b"ctg" + b"bs.cn",
    b"ctg" + b"bs.",
    b"Tmc" + b".",
    b"tmc" + b"_",
    b"Doc" + b"king",
    b"ctg" + b"-mice",
    b"zl" + b"bank",
    b"XF1GkRve9s4Ht9" + b"I3Mha1v6St9nbCoL5UIL7C4KXOno",
    b"10.113." + b"0.",
    b"10.113." + b"5.",
]


def tracked_files():
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    return [name for name in names if name]


def tracked_modes():
    raw = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=ROOT).decode()
    modes = {}
    for entry in filter(None, raw.split("\0")):
        meta, name = entry.split("	", 1)
        modes[name] = meta.split(" ", 1)[0]
    return modes


def check():
    failures = []
    modes = tracked_modes()
    for name in tracked_files():
        path = Path(name)
        if (
            path.name in DENIED
            or any(
                x in path.parts
                for x in [".release", "runtime", "integration-fixtures", "__pycache__"]
            )
            or path.suffix in {".pem", ".key", ".sqlite3", ".log"}
        ):
            failures.append((name, "prohibited file"))
            continue
        if modes.get(name) not in {"100644", "100755"}:
            failures.append((name, "unexpected Git entry type"))
            continue
        disk = ROOT / name
        try:
            raw = disk.read_bytes()
        except OSError:
            failures.append((name, "missing tracked file"))
            continue
        if len(raw) > 2 * 1024 * 1024:
            failures.append((name, "oversized source"))
            continue
        if any(re.search(pattern, raw, re.I) for pattern in PATTERNS) or any(
            item in raw for item in PRIVATE_LITERALS
        ):
            failures.append((name, "possible credential or private identifier"))
    for name, reason in failures:
        print(reason + ": " + name)
    if failures:
        raise SystemExit("Repository check failed; no credential values printed.")
    print(
        f"Repository check passed: {len(tracked_files())} tracked source files; no credential values printed."
    )


if __name__ == "__main__":
    check()

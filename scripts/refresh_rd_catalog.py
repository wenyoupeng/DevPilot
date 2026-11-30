"""Build a read-only R&D catalog from installed CLIs and trusted Git checkouts."""

import argparse
import json
import os
import re
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from devpilot.knowledge.git_identity import normalize_git_remote
from devpilot.rd.catalog import discover_catalog


def codex_models(binary):
    if os.name != "posix":
        return []
    with tempfile.TemporaryDirectory(prefix="rd-codex-models-") as root:
        with subprocess.Popen(
            [binary, "app-server", "--listen", "stdio://"],
            cwd=root,
            env={"PATH": os.defpath, "HOME": root, "CODEX_HOME": root},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        ) as child:
            pending = bytearray()

            def send(message):
                child.stdin.write((json.dumps(message) + "\n").encode())

            def response(request_id):
                until = time.monotonic() + 7
                while time.monotonic() < until:
                    while (end := pending.find(b"\n")) >= 0:
                        message = json.loads(pending[:end])
                        del pending[: end + 1]
                        if isinstance(message, dict) and message.get("id") == request_id:
                            return message.get("result", {})
                    remaining = max(0, until - time.monotonic())
                    if not select.select([child.stdout], [], [], remaining)[0]:
                        break
                    chunk = os.read(child.stdout.fileno(), 16 * 1024)
                    if not chunk or len(pending) + len(chunk) > 256 * 1024:
                        break
                    pending.extend(chunk)
                return {}

            try:
                send(
                    {
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "clientInfo": {
                                "name": "rd-catalog",
                                "title": "研发组配置",
                                "version": "1",
                            }
                        },
                    }
                )
                if not response(1):
                    return []
                send({"method": "initialized"})
                send(
                    {
                        "id": 2,
                        "method": "model/list",
                        "params": {"includeHidden": False, "limit": 100},
                    }
                )
                return [
                    {"id": item.get("model") or item.get("id"), "label": item.get("displayName")}
                    for item in response(2).get("data", [])
                    if isinstance(item, dict)
                ]
            finally:
                child.stdin.close()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()


def devin_models(binary):
    reply = subprocess.run(
        [binary, "models", "list", "--format", "json"],
        check=True,
        timeout=12,
        capture_output=True,
        stdin=subprocess.DEVNULL,
    )
    if len(reply.stdout) > 2 * 1024 * 1024:
        return []
    return [
        {"id": family.get("slug"), "label": family.get("family_label")}
        for family in json.loads(reply.stdout).get("families", [])
        if isinstance(family, dict)
    ]


def repository_remote(value):
    host, port, pathname = normalize_git_remote(value)
    if value.lower().startswith("https://"):
        return f"https://{host}" + (f":{port}" if port else "") + f"/{pathname}.git"
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        options = ["-p", str(port)] if port else []
        try:
            reply = subprocess.run(
                ["ssh", "-G", *options, host],
                capture_output=True,
                check=True,
                timeout=3,
                text=True,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        else:
            for line in reply.stdout.splitlines():
                key, _, raw = line.partition(" ")
                if key == "hostname" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", raw):
                    host = raw
                if key == "port" and raw.isascii() and raw.isdigit() and 1 <= int(raw) <= 65535:
                    port = int(raw) if raw != "22" else None
    return f"ssh://git@{host}" + (f":{port}" if port else "") + f"/{pathname}.git"


def registered_checkout(path, ident):
    command = ["git", "-C", str(path)]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")

    def read(*args):
        return subprocess.run(
            command + list(args),
            capture_output=True,
            check=True,
            timeout=10,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        ).stdout.strip()

    remote = repository_remote(read("remote", "get-url", "origin"))
    project = discover_catalog(
        [{"id": ident, "name": path.name}], project_paths={ident: path}, host_catalog=os.devnull
    )["projects"][0]
    branches = [item["id"] for item in project["branches"]]
    default = project["default_branch"]
    try:
        rows = read("ls-remote", "--symref", "origin", "HEAD", "refs/heads/*").splitlines()
    except (OSError, subprocess.SubprocessError):
        rows = []
    if rows:
        branches = [
            ref.removeprefix("refs/heads/")
            for _, ref in (line.split("\t", 1) for line in rows)
            if ref.startswith("refs/heads/")
        ]
        default = next(
            (
                line.removeprefix("ref: refs/heads/").split("\t", 1)[0]
                for line in rows
                if line.startswith("ref: refs/heads/")
            ),
            default,
        )
    return {
        "remote": remote,
        "branches": branches[:500],
        "default_branch": default,
        "checks": project["checks"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, action="append", default=[])
    args = parser.parse_args()
    options = discover_catalog((), host_catalog=os.devnull)
    for executor in options["executors"]:
        probe = {"codex": codex_models, "devin": devin_models}[executor["id"]]
        try:
            executor["models"] = probe(shutil.which(executor["id"]))[:100]
        except (OSError, ValueError, subprocess.SubprocessError):
            executor["models"] = []
    projects = [
        registered_checkout(path.resolve(strict=True), str(index))
        for index, path in enumerate(args.repository)
    ]
    print(
        json.dumps(
            {"executors": options["executors"], "tools": options["tools"], "projects": projects},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

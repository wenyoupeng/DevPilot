"""Standalone Windows client installer/context checker and secret-free stdio HTTPS bridge."""

import argparse
import concurrent.futures
import contextlib
import datetime
import getpass
import hashlib
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import warnings
from pathlib import Path

ORIGIN = "https://demo.example.com"
BEGIN = "<!-- DEVPILOT_WORKFLOW_BEGIN -->"
END = "<!-- DEVPILOT_WORKFLOW_END -->"
LEGACY_BEGIN = "<!-- WEN_KB_WORKFLOW_BEGIN -->"
LEGACY_END = "<!-- WEN_KB_WORKFLOW_END -->"
TRANSACTION = None

SEARCH_REMINDER = "DevPilot：项目定位后，每次任务最多一次 kb_search（代表性关键词，limit 不超过 3）；仅有明显相关且需要核实的结果时最多读取一篇。无有用结果或服务失败就继续任务，不反复搜索；用户明确要求深入检索时除外。未知项目询问一次，服务失败不等于无历史。"
STOP_REMINDER = "DevPilot阶段检查：若刚形成有复用价值的排查结论，请查重并调用 kb_preview_save，然后优先调用 kb_confirm_save 展示完整预览并让用户决定；不支持交互时聊天明确确认。同一阶段已询问、拒绝或正在等待答复时不要重复询问；普通问答无需记录；未验证结论只能是 investigation。完成此检查即可结束，不要继续触发检查。"


def hook_response(client, event, payload, state):
    if event == "prompt":
        prompt = payload.get("prompt", payload.get("user_prompt", ""))
        if prompt != STOP_REMINDER:
            state["generation"] = state.get("generation", 0) + 1
        return {"continue": True} if client == "cursor" else {}
    if event == "start":
        key = "searched"
        if state.get(key):
            return {}
        state[key] = True
        if client == "cursor":
            return {"additional_context": SEARCH_REMINDER}
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": SEARCH_REMINDER,
            }
        }
    if event != "stop" or payload.get("stop_hook_active") or payload.get("loop_count", 0) > 0:
        return {}
    text = payload.get("last_assistant_message") or ""
    if text and not re.search(
        r"根因|原因|定位|修复|验证|结论|实锤|确定|已解决|排查|完成|上线|root cause|fixed|resolved|verified|confirmed|conclusion|investigat|diagnos",
        text,
        re.I,
    ):
        return {}
    if text and re.search(r"是否.{0,12}(上传|提交)|已提交.{0,8}审核|不上传|不再.{0,8}询问", text):
        return {}
    turn = str(payload.get("turn_id") or payload.get("generation_id") or state.get("generation", 0))
    fingerprint = hashlib.sha256(turn.encode()).hexdigest()
    checked = state.setdefault("checked_turns", [])
    if fingerprint in checked:
        return {}
    checked.append(fingerprint)
    del checked[:-30]
    if client == "cursor":
        return {"followup_message": STOP_REMINDER}
    if client == "codebuddy":
        return {"continue": False, "reason": STOP_REMINDER}
    return {"decision": "block", "reason": STOP_REMINDER}


def hook(args):
    payload = json.load(sys.stdin)
    session = payload.get("session_id") or payload.get("conversation_id")
    if not isinstance(session, str) or not session:
        sys.stdout.write("{}\n")
        return
    folder = home_dir() / "hook-state"
    folder.mkdir(parents=True, exist_ok=True)
    ident = hashlib.sha256((args.client + session).encode()).hexdigest()
    state_file = folder / (ident + ".json")
    try:
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    except (OSError, ValueError):
        state = {}
    result = hook_response(args.client, args.event, payload, state)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=folder, delete=False
    ) as stream:
        json.dump(state, stream)
        temporary = stream.name
    os.replace(temporary, state_file)
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")


def install_hooks(home, helper, backup):
    for client, relative in [
        ("codex", ".codex/hooks.json"),
        ("claude", ".claude/settings.json"),
        ("codebuddy", ".codebuddy/settings.json"),
        ("cursor", ".cursor/hooks.json"),
    ]:
        target = home / relative
        data = json.loads(target.read_text(encoding="utf-8-sig")) if target.exists() else {}
        if client == "cursor":
            data.setdefault("version", 1)
        hooks = data.setdefault("hooks", {})
        for event in ["start", "prompt", "stop"]:
            name = (
                {"start": "sessionStart", "prompt": "beforeSubmitPrompt", "stop": "stop"}[event]
                if client == "cursor"
                else {"start": "SessionStart", "prompt": "UserPromptSubmit", "stop": "Stop"}[event]
            )
            # Windows Cursor uses PowerShell; CodeBuddy uses Git Bash. Forward
            # slashes and quoted executable/script paths work for these shells.
            command = (
                '"'
                + sys.executable.replace("\\", "/")
                + '" "'
                + str(helper).replace("\\", "/")
                + '" hook --client '
                + client
                + " --event "
                + event
            )
            if client in ("cursor", "codex") and os.name == "nt":
                command = "& " + command
            entry = {"command": command, "timeout": 5}
            if client != "cursor":
                entry = {"hooks": [dict(entry, type="command")]}
            previous = hooks.setdefault(name, [])
            previous[:] = [
                item
                for item in previous
                if "devpilot-client.py" not in json.dumps(item)
                or " hook --client " + client not in json.dumps(item)
            ]
            previous.append(entry)
        write(target, json.dumps(data, ensure_ascii=False, indent=2), backup)


class Transaction:
    def __init__(self):
        self.files = {}
        self.old_environment = {
            name: user_env(name)
            for name in [
                "knowledgePath",
                "DEVPILOT_CLIENT",
                "WEN_KB_CLIENT",
                "DEVPILOT_MCP_AUTH",
                "WEN_KB_MCP_AUTH",
            ]
        }

    def watch(self, path):
        path = Path(path)
        if path.is_symlink() or any(p.is_symlink() for p in path.parents):
            raise ValueError("配置为符号链接，停止安装")
        if path not in self.files:
            self.files[path] = path.read_bytes() if path.exists() else None

    def restore(self):
        errors = []
        for path, body in reversed(list(self.files.items())):
            try:
                if body is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(body)
            except OSError:
                errors.append(str(path))
        if os.name == "nt":
            import winreg

            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE
                ) as k:
                    for name, value in self.old_environment.items():
                        if value:
                            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
                        else:
                            with contextlib.suppress(FileNotFoundError):
                                winreg.DeleteValue(k, name)
            except OSError:
                errors.append("knowledgePath/DEVPILOT_CLIENT")
        if errors:
            raise ValueError("安装回滚未完成，请检查备份与这些位置：" + ", ".join(errors))


def user_env(name):
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                return winreg.QueryValueEx(k, name)[0]
        except FileNotFoundError:
            pass
    return os.environ.get(name, "")


def modern_env_name(name):
    if name.startswith("WEN_KB_"):
        stem = name[len("WEN_KB_") :]
        return "DEVPILOT_KB_PATH" if stem == "PATH" else "DEVPILOT_" + stem
    return name


def legacy_env_name(name):
    if name.startswith("DEVPILOT_"):
        stem = name[len("DEVPILOT_") :]
        return "WEN_KB_PATH" if stem == "KB_PATH" else "WEN_KB_" + stem
    return name


def user_env_migrated(name):
    modern = modern_env_name(name)
    legacy = legacy_env_name(modern)
    return user_env(modern) or (user_env(legacy) if legacy != modern else "")


def default_home_dir():
    return Path(os.environ.get("APPDATA", str(Path.home() / ".config"))) / "DevPilot"


def legacy_default_home_dir():
    return Path(os.environ.get("APPDATA", str(Path.home() / ".config"))) / "WenKnowledge"


def home_dir():
    registered = user_env_migrated("DEVPILOT_CLIENT")
    if registered:
        path = Path(registered)
        if (
            not path.is_absolute()
            or path.name != "devpilot-client.py"
            or path.parent.name not in {"DevPilot", "WenKnowledge"}
        ):
            raise ValueError("DEVPILOT_CLIENT需要指向DevPilot目录内的绝对helper路径")
        return path.parent
    primary = default_home_dir()
    legacy = legacy_default_home_dir()
    if not (primary / "client.json").exists() and (legacy / "client.json").exists():
        return legacy
    return primary


def opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )


def profile(company=None):
    script = Path(__file__).resolve()
    adjacent = script.with_name("client.json")
    path = (
        adjacent
        if script.name == "devpilot-client.py" and adjacent.is_file()
        else home_dir() / "client.json"
    )
    if not path.is_file():
        raise ValueError(
            "找不到client.json；请检查已登记的DEVPILOT_CLIENT及其同目录配置，不要全局覆盖APPDATA"
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    if "profiles" in data:
        chosen = company or user_env("knowledgePath")
        if chosen not in data["profiles"]:
            raise ValueError("当前公司未安装接入配置，请先 install --company")
        return data["profiles"][chosen]
    if company and data.get("knowledge_path") != company:
        raise ValueError("当前公司未安装接入配置")
    return data


def credential_env(company):
    if company == "acme-travel":
        return "DEVPILOT_MCP_AUTH"
    return "DEVPILOT_MCP_AUTH_" + hashlib.sha256(company.encode()).hexdigest()[:16].upper()


def legacy_credential_env(company):
    return legacy_env_name(credential_env(company))


def legacy_service_name(service):
    return "wen_kb" + service[len("devpilot_kb") :]


def owned_legacy_entry(entry, endpoint, company, env_name):
    if not isinstance(entry, dict):
        return False
    urls = {endpoint, ORIGIN + "/mcp"} if company == "acme-travel" else {endpoint}
    headers = (
        entry.get("env_http_headers", {})
        if isinstance(entry.get("env_http_headers", {}), dict)
        else {}
    )
    authorization = headers.get("Authorization") or entry.get("headers", {}).get(
        "Authorization", ""
    )
    authorization = authorization.replace("${env:", "").replace("}", "")
    return entry.get("url", "").split("?")[0] in urls and authorization in {
        env_name,
        legacy_env_name(env_name),
        "",
    }


def key_auth(value=None):
    auth = value if value is not None else user_env_migrated("DEVPILOT_MCP_AUTH")
    if not isinstance(auth, str) or not re.fullmatch(r"Bearer kbm_[A-Za-z0-9_-]{43}", auth):
        raise ValueError(
            "需要账号绑定的 MCP Key；请运行 install 或 credential 在本地隐藏输入，旧 Basic 密码连接已停用"
        )
    return auth


def fetch_catalog(company="", authorization=None):
    auth = key_auth(authorization)
    req = urllib.request.Request(
        ORIGIN + "/client/connection?" + urllib.parse.urlencode({"knowledge_path": company}),
        headers={"Authorization": auth},
    )
    with opener().open(req, timeout=20) as response:
        return json.load(response)


def input_key():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            value = getpass.getpass("粘贴账号绑定的 MCP Key（隐藏输入，不要发送到聊天）：").strip()
        except getpass.GetPassWarning:
            raise ValueError("当前终端不支持隐藏输入，请在交互 PowerShell 窗口运行") from None
    return key_auth("Bearer " + value)


def save_key(auth, company):
    key_auth(auth)
    if os.name == "nt":
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, credential_env(company), 0, winreg.REG_SZ, auth)
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, legacy_credential_env(company))
    else:
        raise ValueError(
            "此安装器仅负责 Windows 用户级凭据；其他系统请在本机安全设置 DEVPILOT_MCP_AUTH"
        )


def managed(previous, rules, replace_legacy=False):
    block = BEGIN + "\n" + rules.strip() + "\n" + END
    counts = [(BEGIN, END), (LEGACY_BEGIN, LEGACY_END)]
    if (
        any(previous.count(begin) != previous.count(end) for begin, end in counts)
        or sum(previous.count(begin) for begin, _ in counts) > 1
    ):
        raise ValueError("规则标记异常，停止以保留原文")
    if BEGIN in previous:
        return re.sub(
            re.escape(BEGIN) + r".*?" + re.escape(END), lambda _: block, previous, flags=re.S
        )
    if LEGACY_BEGIN in previous:
        return re.sub(
            re.escape(LEGACY_BEGIN) + r".*?" + re.escape(LEGACY_END),
            lambda _: block,
            previous,
            flags=re.S,
        )
    if replace_legacy and previous.startswith(
        ("# 项目开发与本地知识库规则", "# 项目开发与 Obsidian 知识沉淀规则")
    ):
        return block + "\n"
    if any(s in previous for s in ["knowledge_base_path:", "默认少写", "每次修改前必须执行"]):
        raise ValueError("发现旧知识库规则。核对备份后使用 --replace-legacy；不会自动删除其他规范")
    return previous.rstrip() + "\n\n" + block + "\n"


def cursor_rules(previous, rules):
    updated = managed(previous, rules)
    if not updated.startswith("---\n"):
        return "---\nalwaysApply: true\n---\n" + updated
    if "\n---\n" not in updated[4:]:
        raise ValueError("Cursor规则 front matter 未闭合，未覆盖")
    header, body = updated[4:].split("\n---\n", 1)
    if not re.search(r"^alwaysApply\s*:", header, re.M):
        header += "\nalwaysApply: true"
    return "---\n" + header + "\n---\n" + body


def write(path, text, backup):
    path = Path(path)
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise ValueError("拒绝修改符号链接配置")
    if TRANSACTION:
        TRANSACTION.watch(path)
    if path.exists():
        name = hashlib.sha256(str(path).encode()).hexdigest()[:12] + "-" + path.name
        shutil.copy2(path, backup / name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def configure(args, data):
    global TRANSACTION
    TRANSACTION = Transaction()
    try:
        _configure(args, data)
    except Exception:
        TRANSACTION.restore()
        raise
    finally:
        TRANSACTION = None


def _service_name(args, data, profiles, configured):
    same = [
        name
        for name, entry in configured.get("mcp_servers", {}).items()
        if entry.get("url", "").split("?")[0] == data["mcp_url"]
        and re.fullmatch(r"(?:devpilot|wen)_kb(?:_[a-f0-9]{16})?", name)
    ]
    service = profiles.get(args.company, {}).get("service_name") or (
        same[0]
        if len(same) == 1 and same[0].startswith("devpilot_")
        else (
            "devpilot_kb" if args.company == "acme-travel" else "devpilot_kb_" + data["company_id"]
        )
    )
    if isinstance(service, str) and re.fullmatch(r"wen_kb(?:_[a-f0-9]{16})?", service):
        service = "devpilot_" + service[len("wen_") :]
    if not re.fullmatch(r"devpilot_kb(?:_[a-f0-9]{16})?", service):
        raise ValueError("无效 MCP 连接名称")
    return service


def _write_client_mcp(home, service, legacy_service, endpoint, env_name, helper, args, backup):
    cursor = home / ".cursor" / "mcp.json"
    settings = json.loads(cursor.read_text(encoding="utf-8-sig")) if cursor.exists() else {}
    prior = settings.setdefault("mcpServers", {}).get(service)
    if prior and prior.get("url") not in {endpoint, ORIGIN + "/mcp"}:
        raise ValueError("已有不同的 Cursor MCP 配置，未覆盖")
    settings["mcpServers"][service] = {
        "url": endpoint,
        "headers": {"Authorization": "${env:" + env_name + "}"},
    }
    legacy_prior = settings["mcpServers"].get(legacy_service)
    if owned_legacy_entry(legacy_prior, endpoint, args.company, env_name):
        settings["mcpServers"].pop(legacy_service, None)
    write(cursor, json.dumps(settings, ensure_ascii=False, indent=2), backup)
    for target in [home / ".claude.json", home / ".codebuddy/.mcp.json"]:
        settings = json.loads(target.read_text(encoding="utf-8-sig")) if target.exists() else {}
        servers = settings.setdefault("mcpServers", {})
        bridge = {
            "type": "stdio",
            "command": sys.executable,
            "args": [str(helper), "bridge", "--company", args.company],
        }
        if service in servers and servers[service] != bridge:
            raise ValueError("已有不同的 " + str(target) + " MCP 配置，未覆盖")
        servers[service] = bridge
        legacy_bridge = servers.get(legacy_service)
        if isinstance(legacy_bridge, dict) and "devpilot-client.py" in json.dumps(legacy_bridge):
            servers.pop(legacy_service, None)
        write(target, json.dumps(settings, ensure_ascii=False, indent=2), backup)


def _register_devin(service, helper, company, devin, home, backup):
    executable = shutil.which("devin")
    if executable:
        # Use the official CLI to select its real user configuration path.
        for p in [devin / "mcp_config.json", home / ".config/devin/mcp_config.json"]:
            TRANSACTION.watch(p)
            if p.exists():
                shutil.copy2(
                    p,
                    backup / ("devin-" + hashlib.sha256(str(p).encode()).hexdigest()[:8] + ".json"),
                )
        probe = subprocess.run([executable, "mcp", "get", service], capture_output=True)
        if probe.returncode == 0:
            existing = probe.stdout.decode("utf-8", errors="replace")
            if ORIGIN + "/mcp" not in existing and not (
                "devpilot-client.py" in existing and "bridge" in existing
            ):
                raise ValueError("已有不同的Devin devpilot_kb配置，未覆盖；请核对后调整")
        # An inherited Cursor HTTP definition is not a verified Devin credential transport.
        if (
            probe.returncode != 0
            or "--company" not in existing
            or company not in existing
            or not (
                str(helper).replace("\\", "/").casefold() in existing.replace("\\", "/").casefold()
                and "bridge" in existing
            )
        ):
            result = subprocess.run(
                [
                    executable,
                    "mcp",
                    "add",
                    "--scope",
                    "user",
                    service,
                    "--",
                    sys.executable,
                    str(helper),
                    "bridge",
                    "--company",
                    company,
                ],
                capture_output=True,
            )
            if result.returncode:
                raise ValueError("Devin MCP配置未更新，已保留备份，请查看平台接入指南")


def _write_windows_env(helper, env_name, args):
    if os.name != "nt":
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        if not user_env("knowledgePath"):
            winreg.SetValueEx(k, "knowledgePath", 0, winreg.REG_SZ, args.company)
        winreg.SetValueEx(k, "DEVPILOT_CLIENT", 0, winreg.REG_SZ, str(helper))
        if getattr(args, "authorization", None):
            winreg.SetValueEx(k, env_name, 0, winreg.REG_SZ, args.authorization)
        for legacy_name in ("WEN_KB_CLIENT", legacy_env_name(env_name)):
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(k, legacy_name)
    with contextlib.suppress(Exception):
        import ctypes

        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 1000, None)


def _write_codex_config(codex, service, legacy_service, endpoint, env_name, company, backup):
    # Store only a reference to the existing credential environment variable.
    config = codex / "config.toml"
    old = config.read_text(encoding="utf-8-sig") if config.exists() else ""
    import tomllib

    parsed = tomllib.loads(old)
    entry = parsed.get("mcp_servers", {}).get(service)
    if entry is None:
        old += (
            "\n[mcp_servers."
            + service
            + ']\nurl = "'
            + endpoint
            + '"\nenv_http_headers = { Authorization = "'
            + env_name
            + '" }\n'
        )
    else:
        valid_urls = {endpoint}
        if company == "acme-travel":
            valid_urls.add(ORIGIN + "/mcp")
        if (
            entry.get("url", "").split("?")[0] not in valid_urls
            or entry.get("env_http_headers", {}).get("Authorization") != env_name
        ):
            raise ValueError("现有 Codex 公司 MCP 配置不同，未覆盖")
        pattern = r"(\[mcp_servers\." + re.escape(service) + r"\][^\[]*)"

        def update(match):
            return re.sub(r"(?m)^url\s*=.*$", lambda _: 'url = "' + endpoint + '"', match[0])

        old = re.sub(pattern, update, old)
        if tomllib.loads(old)["mcp_servers"][service]["url"] != endpoint:
            raise ValueError("无法安全迁移原 MCP 配置，请人工核对")
    legacy_service = legacy_service_name(service)
    legacy_entry = parsed.get("mcp_servers", {}).get(legacy_service)
    if legacy_entry is not None and owned_legacy_entry(legacy_entry, endpoint, company, env_name):
        pattern = r"(?ms)^\[mcp_servers\." + re.escape(legacy_service) + r"\]\s*\n.*?(?=^\[|\Z)"
        migrated = re.sub(pattern, "", old)
        if tomllib.loads(migrated).get("mcp_servers", {}).get(service, {}).get("url") == endpoint:
            old = migrated
    write(config, old, backup)


def _write_repo_rules(args, data, backup):
    if not args.repo:
        return
    root = repo_root(args.repo)
    path = root / ".cursor/rules/devpilot-knowledge.mdc"
    legacy_path = root / ".cursor/rules/wen-knowledge.mdc"
    old = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    legacy_old = legacy_path.read_text(encoding="utf-8-sig") if legacy_path.exists() else ""
    if old and BEGIN not in old and LEGACY_BEGIN not in old:
        raise ValueError("已有同名Cursor规则，未覆盖")
    if not old and legacy_old and LEGACY_BEGIN in legacy_old:
        old = legacy_old
    write(path, cursor_rules(old, data["workflow"]), backup)
    if legacy_old and (LEGACY_BEGIN in legacy_old or BEGIN in legacy_old):
        TRANSACTION.watch(legacy_path)
        legacy_path.unlink()
    for filename in ["AGENTS.md", "AGENTS.override.md"]:
        project_rules = root / filename
        if project_rules.exists():
            prior = project_rules.read_text(encoding="utf-8-sig")
            if (
                BEGIN in prior
                or LEGACY_BEGIN in prior
                or any(s in prior for s in ["knowledge_base_path:", "默认少写", "本地知识库规则"])
            ):
                write(project_rules, managed(prior, data["workflow"], args.replace_legacy), backup)


def _configure(args, data):
    folder = default_home_dir()
    folder.mkdir(parents=True, exist_ok=True)
    # Use the physical MSIX location when Windows exposes APPDATA as an alias.
    if os.name == "nt":
        cache = (
            Path.home()
            / "AppData/Local/Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Roaming/DevPilot"
        )
        if cache.is_dir() and os.path.samefile(folder, cache):
            folder = cache
    backup = folder / "backups" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True)
    env_name = credential_env(args.company)
    TRANSACTION.old_environment[env_name] = user_env(env_name)
    TRANSACTION.old_environment[legacy_env_name(env_name)] = user_env(legacy_env_name(env_name))
    data = dict(data, credential_env=env_name)
    helper = folder / "devpilot-client.py"
    write(helper, Path(__file__).read_text(encoding="utf-8-sig"), backup)
    install_hooks(Path.home(), helper, backup)
    existing_profile = folder / "client.json"
    legacy_profile = legacy_default_home_dir() / "client.json"
    profile_source = existing_profile if existing_profile.exists() else legacy_profile
    previous = (
        json.loads(profile_source.read_text(encoding="utf-8")) if profile_source.exists() else {}
    )
    profiles = previous.get("profiles", {})
    if previous.get("knowledge_path"):
        profiles[previous["knowledge_path"]] = previous
    import tomllib

    codex_config = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "config.toml"
    configured = (
        tomllib.loads(codex_config.read_text(encoding="utf-8-sig")) if codex_config.exists() else {}
    )
    service = _service_name(args, data, profiles, configured)
    data["service_name"] = service
    profiles[args.company] = data
    write(
        existing_profile, json.dumps({"profiles": profiles}, ensure_ascii=False, indent=2), backup
    )
    endpoint = data["mcp_url"]
    if endpoint != ORIGIN + "/mcp/" + hashlib.sha256(args.company.encode()).hexdigest()[:16]:
        raise ValueError("公司 MCP 地址不匹配")
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME", str(home / ".codex")))
    devin = Path(os.environ.get("APPDATA", str(home / ".config"))) / "devin"
    for path in [
        codex / "AGENTS.md",
        devin / "AGENTS.md",
        home / ".claude/CLAUDE.md",
        home / ".codebuddy/CODEBUDDY.md",
    ]:
        old = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        write(path, managed(old, data["workflow"], args.replace_legacy), backup)
    legacy_service = legacy_service_name(service)
    _write_codex_config(codex, service, legacy_service, endpoint, env_name, args.company, backup)
    _write_client_mcp(home, service, legacy_service, endpoint, env_name, helper, args, backup)
    write(folder / "cursor-user-rules.md", data["workflow"], backup)
    _write_repo_rules(args, data, backup)
    _register_devin(service, helper, args.company, devin, home, backup)
    _write_windows_env(helper, env_name, args)
    sys.stdout.write("已安装规则版本 " + data["version"] + "；备份：" + str(backup) + "\n")
    sys.stdout.write("Helper已登记为Windows用户环境变量DEVPILOT_CLIENT：" + str(helper) + "\n")
    sys.stdout.write(
        "Cursor全局User Rules需在设置中粘贴cursor-user-rules.md；--repo可安装当前项目规则。重启全部客户端后验证实际加载。\n"
    )


def repo_root(value):
    result = subprocess.run(
        ["git", "-C", str(value), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if result.returncode:
        raise ValueError("当前目录不是有效Git代码仓库，不能猜测项目")
    return Path(result.stdout.strip())


def _sanitize_remote(remote):
    if not remote:
        return ""
    from urllib.parse import urlsplit, urlunsplit

    if "://" in remote:
        parsed = urlsplit(remote)
        if parsed.query or parsed.fragment:
            raise ValueError("Git 地址包含查询参数或片段，请管理员核对")
        if parsed.username or parsed.password:
            host = parsed.hostname or ""
            if parsed.port:
                host += ":" + str(parsed.port)
            return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    elif "@" in remote and ":" in remote:
        return remote.split("@", 1)[1]
    return remote


def _resolve_project(company, remote, directory):
    resolved = relay(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "kb_resolve_project",
                "arguments": {
                    "knowledge_path": company,
                    "remote": remote,
                    "directory": directory,
                },
            },
        },
        company,
    )
    if resolved.get("error") or resolved.get("result", {}).get("isError"):
        raise ValueError("项目定位失败，请检查服务和 Git 地址；不能猜测项目")
    result = resolved["result"]
    parsed = result.get("structuredContent") or json.loads(result["content"][0]["text"])
    project = (
        parsed.get("project") if parsed.get("status") in ("matched", "matched_legacy") else None
    )
    return parsed, project


def context(args):
    company = args.company or user_env("knowledgePath")
    data = profile(company)
    if not company:
        raise ValueError("缺少用户环境变量knowledgePath")
    if company != data["knowledge_path"]:
        raise ValueError("公司已切换，请重新install更新授权项目映射，不跨公司兜底")
    current = relay(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "kb_list", "arguments": {"knowledge_path": company, "limit": 1}},
        },
        company,
    )
    result = current.get("result", {})
    if result.get("isError"):
        raise ValueError("公司目录读取失败，不能把服务故障当作无历史记录")
    scope = result.get("structuredContent") or json.loads(result["content"][0]["text"])
    if "projects" not in scope:
        raise ValueError("服务器仍是旧接口，项目映射不可用；升级后再检查，不把它当成无历史案例")
    root = repo_root(args.repo or Path.cwd())
    mapping = {k.casefold(): v for k, v in scope["projects"].items()}
    origin = subprocess.run(
        ["git", "-C", str(root), "remote", "get-url", "--all", "origin"],
        capture_output=True,
        text=True,
    )
    origins = (
        list(dict.fromkeys(line.strip() for line in origin.stdout.splitlines() if line.strip()))
        if origin.returncode == 0
        else []
    )
    if len(origins) > 1:
        raise ValueError("origin 包含多个地址，请询问管理员核对项目，不能自动猜测")
    remote = _sanitize_remote(origins[0] if origins else "")
    listed = relay({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, company)
    if "error" in listed or not isinstance(listed.get("result", {}).get("tools"), list):
        raise ValueError("无法获取 MCP 工具列表，不能猜测项目")
    available = {tool.get("name") for tool in listed["result"]["tools"]}
    parsed = {}
    if "kb_resolve_project" not in available:
        project = mapping.get(root.name.casefold())
    else:
        parsed, project = _resolve_project(company, remote, root.name)
    if not project:
        raise ValueError("项目未登记，请询问管理员核对当前公司的项目映射")
    return {
        "knowledge_path": company,
        "project": project,
        "project_id": parsed.get("project_id"),
        "knowledge_directory": parsed.get("knowledge_directory", "项目/" + project),
        "repository": str(root),
        "rule_version": data["version"],
        "project_spec": "项目/" + project + "/项目说明.md",
    }


def relay(message, company=None):
    data = profile(company)
    chosen = data["knowledge_path"]
    expected = ORIGIN + "/mcp/" + hashlib.sha256(chosen.encode()).hexdigest()[:16]
    endpoint = data.get("mcp_url", ORIGIN + "/mcp")
    if endpoint != expected and not (chosen == "acme-travel" and endpoint == ORIGIN + "/mcp"):
        raise ValueError("公司 MCP 地址不可信")
    auth = key_auth(user_env_migrated(data.get("credential_env", credential_env(chosen))))
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(message).encode(),
        headers={
            "Authorization": auth,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
    )
    with opener().open(req, timeout=60) as r:
        raw = r.read(1024 * 1024)
        return json.loads(raw) if raw else None


def _forward_error(message, emit):
    if "method" in message and "id" in message:
        emit(
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {
                    "code": -32000,
                    "message": "Knowledge bridge request failed; reconnect or check authentication/network. No credential logged.",
                },
            }
        )


def _dispatch_line(line, forward, workers):
    if len(line) > 768 * 1024:
        return
    try:
        message = json.loads(line)
    except ValueError:
        return
    if not isinstance(message, dict):
        return
    if message.get("method") == "initialize" or "method" not in message or "id" not in message:
        forward(message)
    else:
        workers.submit(forward, message)


def _relay_sse(response, emit):
    event = []
    size = 0
    for raw in response:
        size += len(raw)
        if size > 2 * 1024 * 1024:
            raise ValueError("Response too large")
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            event.append(line[5:].lstrip())
        elif not line and event:
            emit(json.loads("\n".join(event)))
            event = []
            size = 0


def bridge(company=None):
    # A tool request must not block reading stdin: elicitation responses arrive
    # on stdin while the original HTTP/SSE request is still waiting for the user.
    data = profile(company)
    chosen = data["knowledge_path"]
    endpoint = data["mcp_url"]
    expected = ORIGIN + "/mcp/" + hashlib.sha256(chosen.encode()).hexdigest()[:16]
    if endpoint != expected:
        raise ValueError("公司 MCP 地址不可信")
    session = [None]
    output_lock = threading.Lock()

    def emit(message):
        with output_lock:
            sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def forward(message):
        try:
            headers = {
                "Authorization": key_auth(
                    user_env_migrated(data.get("credential_env", credential_env(chosen)))
                ),
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            }
            if session[0]:
                headers["MCP-Session-Id"] = session[0]
            request = urllib.request.Request(
                endpoint, data=json.dumps(message).encode(), headers=headers
            )
            with opener().open(request, timeout=300) as response:
                if message.get("method") == "initialize":
                    session[0] = response.headers.get("Mcp-Session-Id")
                if response.status in (202, 204):
                    return
                if "text/event-stream" in response.headers.get("Content-Type", ""):
                    _relay_sse(response, emit)
                else:
                    raw = response.read(2 * 1024 * 1024 + 1)
                    if len(raw) > 2 * 1024 * 1024:
                        raise ValueError("Response too large")
                    if raw:
                        emit(json.loads(raw))
        except Exception:
            _forward_error(message, emit)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as workers:
        for line in sys.stdin:
            _dispatch_line(line, forward, workers)


def skills_request(path, company=None, limit=32 * 1024 * 1024):
    """Keep company credentials inside the helper; never follow a credential-bearing redirect."""
    if not path.startswith("/client/skills") or urllib.parse.urlsplit(path).netloc:
        raise ValueError("仅允许平台技能读取接口")
    data = profile(company)
    chosen = data["knowledge_path"]
    auth = key_auth(user_env_migrated(data.get("credential_env", credential_env(chosen))))

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    req = urllib.request.Request(ORIGIN + path, headers={"Authorization": auth})
    try:
        with client.open(req, timeout=60) as response:
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("技能响应超过大小限制")
            return raw
    except urllib.error.HTTPError as exc:
        raise ValueError(
            "技能读取失败（HTTP " + str(exc.code) + "），请检查公司授权、版本及本地凭据"
        ) from None


def _version_from_url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme + "://" + parsed.netloc != ORIGIN or parsed.query or parsed.fragment:
        raise ValueError("技能地址必须来自当前平台且不含查询参数或凭据")
    match = re.fullmatch(
        r"/client/skills/([a-f0-9]{32})/versions/([1-9][0-9]*)/manifest", parsed.path
    )
    if not match:
        raise ValueError("请使用技能详情页复制的版本 manifest 地址")
    return match.groups()


def _validate_download(raw, manifest):
    import io
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            files = archive.infolist()
            expected = {manifest["slug"] + "/" + f["path"]: f for f in manifest["files"]}
            if (
                len(files) != len(expected)
                or {f.filename for f in files} != set(expected)
                or sum(f.file_size for f in files) > 30 * 1024 * 1024
            ):
                raise ValueError("下载包文件清单不一致")
            for f in files:
                import stat

                if f.is_dir() or stat.S_IFMT(f.external_attr >> 16) not in (0, stat.S_IFREG):
                    raise ValueError("下载包包含链接或特殊文件，停止保存")
                content = archive.read(f)
                if (
                    len(content) != expected[f.filename]["size"]
                    or hashlib.sha256(content).hexdigest() != expected[f.filename]["sha256"]
                ):
                    raise ValueError("下载包文件哈希不一致")
    except zipfile.BadZipFile:
        raise ValueError("下载包损坏") from None


def skills(args):
    if args.skill_action == "list":
        sys.stdout.write(skills_request("/client/skills", args.company).decode("utf-8") + "\n")
        return
    if args.url:
        ident, version = _version_from_url(args.url)
    else:
        ident, version = args.id, str(args.version or "")
    if (
        not isinstance(ident, str)
        or not re.fullmatch("[a-f0-9]{32}", ident)
        or not re.fullmatch("[1-9][0-9]{0,5}", version)
    ):
        raise ValueError("请指定 --id 与 --version，或使用 --url 版本地址")
    base = "/client/skills/" + ident + "/versions/" + version
    manifest = json.loads(skills_request(base + "/manifest", args.company, 2 * 1024 * 1024))
    if args.skill_action == "read":
        if not args.path:
            sys.stdout.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            return
        file = next((f for f in manifest["files"] if f["path"] == args.path), None)
        if file is None:
            raise ValueError("包内文件不存在")
        raw = skills_request(
            base + "/files/" + urllib.parse.quote(args.path, safe="/"), args.company
        )
        if hashlib.sha256(raw).hexdigest() != file["sha256"]:
            raise ValueError("文件哈希不一致，停止读取")
        try:
            sys.stdout.write(raw.decode("utf-8") + "\n")
        except UnicodeError:
            raise ValueError("这是二进制资源，请使用 skills download") from None
        return
    if not args.output:
        raise ValueError("下载需要 --output 指定新的 ZIP 文件路径")
    raw = skills_request(base + "/download", args.company)
    _validate_download(raw, manifest)
    target = Path(args.output).absolute()
    if target.is_symlink() or any(p.is_symlink() for p in target.parents):
        raise ValueError("下载目标不能是链接路径")
    with target.open("xb") as stream:
        stream.write(raw)
    sys.stdout.write(
        json.dumps(
            {
                "downloaded": str(target),
                "git_commit": manifest["git_commit"],
                "version": manifest["version"],
            },
            ensure_ascii=False,
        )
        + "\n"
    )


def _check_action(result):
    data = fetch_catalog(
        result["knowledge_path"],
        key_auth(user_env_migrated(credential_env(result["knowledge_path"]))),
    )
    if data["version"] != result["rule_version"]:
        raise ValueError("规则版本已更新，请重新install")
    listed = relay({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, result["knowledge_path"])
    if set(t["name"] for t in listed["result"]["tools"]) != set(data["tools"]):
        raise ValueError("工具清单与平台版本不一致")
    for p in [
        Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "AGENTS.md",
        Path(os.environ.get("APPDATA", str(Path.home() / ".config"))) / "devin/AGENTS.md",
    ]:
        if data["workflow"].strip() not in p.read_text(encoding="utf-8"):
            raise ValueError("客户端规则缺失或版本不一致")
    result["checks"] = (
        "company,project,platform-version,tool-catalog,Codex/Devin-rule-files passed; actual agent loading still needs a new-session check"
    )


def _install_action(args):
    if not args.catalog:
        try:
            args.authorization = key_auth(
                user_env_migrated(credential_env(args.company))
                if args.company
                else user_env_migrated("DEVPILOT_MCP_AUTH")
            )
        except ValueError:
            args.authorization = input_key()
    data = (
        json.loads(Path(args.catalog).read_text(encoding="utf-8"))
        if args.catalog
        else fetch_catalog(args.company, args.authorization)
    )
    if args.company and data["knowledge_path"] != args.company:
        raise ValueError("规则与所选公司不一致")
    args.company = data["knowledge_path"]
    configure(args, data)


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=["install", "credential", "select", "context", "check", "bridge", "skills", "hook"],
    )
    parser.add_argument("--company", default="")
    parser.add_argument("--repo")
    parser.add_argument("--replace-legacy", action="store_true")
    parser.add_argument("--catalog")
    parser.add_argument("--client", choices=["codex", "claude", "codebuddy", "cursor"])
    parser.add_argument("--event", choices=["start", "prompt", "stop"])
    parser.add_argument(
        "skill_action", nargs="?", choices=["list", "read", "download"], default="list"
    )
    parser.add_argument("--id")
    parser.add_argument("--version", type=int)
    parser.add_argument("--path")
    parser.add_argument("--url")
    parser.add_argument("--output")
    args = parser.parse_args()
    if args.action == "hook":
        hook(args)
        return
    if args.action == "skills":
        skills(args)
        return
    if args.action == "bridge":
        bridge(args.company)
        return
    if args.action == "credential":
        auth = input_key()
        data = fetch_catalog(args.company, auth)
        args.company = data["knowledge_path"]
        save_key(auth, args.company)
        sys.stdout.write("Key 已验证并保存到本机用户环境变量；请重新打开客户端。\n")
        return
    if args.action == "install":
        _install_action(args)
        return
    if args.action == "select":
        if not args.company:
            raise ValueError("明确提供 --company")
        profile(args.company)
        if os.name != "nt":
            raise ValueError("请设置本机 knowledgePath")
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "knowledgePath", 0, winreg.REG_SZ, args.company)
        sys.stdout.write("当前公司已切换，请重启客户端：" + args.company + "\n")
        return
    result = context(args)
    if args.action == "check":
        _check_action(result)
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.stderr.write(
            (
                str(error)
                if isinstance(error, ValueError)
                else "接入检查失败："
                + type(error).__name__
                + "。不要分享凭据，请查看平台排障说明。"
            )
            + "\n"
        )
        raise SystemExit(1) from None

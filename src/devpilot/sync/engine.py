"""Conservative two-way Git sync; credentials are supplied by Git/SSH, never here."""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

from devpilot.config import default_repository, knowledge_remotes, legacy_company


class SyncError(Exception):
    pass


ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")


def sensitive_text(text):
    """Reject common live credentials without logging the matching value."""
    patterns = [
        r"-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----",
        r"\bkbm_[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])",
        r"\b(?:sk-proj-|gh[pousr]_|github_pat_|LTAI)[A-Za-z0-9_-]{16,}",
        r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
        r"\beyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}",
        r"https?://[^\s/:@]+:[^\s/@]+@",
        r"https?://[^\s/]+/s/[a-f0-9]{24,}",
        r'(?i)\b(?:password|api[_-]?key|(?:access|refresh|id|api)[_-]?token|token|(?:client[_-]?)?secret|private[_-]?key|credentials?|aws[_-]?secret[_-]?access[_-]?key|authorization)\s*["\']?\s*[:=]\s*["\']?(?:(?:Bearer|Basic)\s+)?(?!<|\$|\[|REDACTED|example|placeholder)[A-Za-z0-9+/_.=-]{12,}',
    ]
    return any(re.search(pattern, text) for pattern in patterns)


def git(repo, *args, check=True, input_data=None):
    try:
        proc = subprocess.run(
            ["git", "-c", "credential.interactive=never", "-C", str(repo), *args],
            env=ENV,
            capture_output=True,
            input=input_data,
            stdin=subprocess.DEVNULL if input_data is None else None,
            timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise SyncError("Git operation timed out: " + args[0]) from exc
    if check and proc.returncode:
        # Deliberately do not log Git's stderr, which can contain credential URLs.
        raise SyncError("Git operation failed: " + args[0])
    return proc


def _nav_root(repo, namespace):
    organization = repo / namespace
    is_junction = getattr(organization, "is_junction", lambda: False)
    if (
        not organization.is_dir()
        or organization.is_symlink()
        or is_junction()
        or organization.is_mount()
        or organization.resolve().parent != repo.resolve()
    ):
        raise SyncError("Organization content must be a real directory within the repository")
    return organization


def _atomic_write(target, content, directory):
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        suffix=".tmp",
        prefix=".devpilot-nav-",
        dir=directory,
        delete=False,
    ) as stream:
        stream.write(content)
        temporary = Path(stream.name)
    os.replace(temporary, target)


def _nav_content(target, block, generated):
    previous = target.read_text(encoding="utf-8") if target.exists() else ""
    pattern = r"<!-- (?:DEVPILOT|WEN_KB)_NAV_BEGIN sha256:([a-f0-9]{64}) -->\n(.*?)\n<!-- (?:DEVPILOT|WEN_KB)_NAV_END -->"
    matches = list(re.finditer(pattern, previous, re.S))
    if len(matches) > 1:
        raise SyncError("Generated navigation has duplicate managed blocks; remove one manually")
    managed = matches[0] if matches else None
    if managed:
        if hashlib.sha256(managed[2].encode("utf-8")).hexdigest() != managed[1]:
            raise SyncError(
                "Generated navigation was manually edited; move custom content outside its managed markers"
            )
        return previous[: managed.start()] + block + previous[managed.end() :]
    if previous == generated or not previous:
        return block + "\n\n<!-- 可在本标记后添加手工笔记或导航，自动同步会保留。 -->\n"
    # Never replace existing unmarked user prose during adoption.
    return previous.rstrip() + "\n\n" + block + "\n"


def _file_group(name):
    if name.startswith("模板/"):
        return "工作模板"
    if "规范" in name:
        return "开发与 AI 规范"
    if "日报和周报/" in name:
        return "日报周报"
    if any(word in name for word in ("排查", "/Bug/", "Bug修复")):
        return "问题排查与 Bug"
    if any(word in name for word in ("经验", "技术沉淀", "最佳实践", "性能优化")):
        return "经验与技术沉淀"
    return "项目与其他资料"


def navigation(repo, namespace="acme-travel"):
    # The new project-spec/case layout owns its homepage; never resurrect deleted legacy navigation.
    if (
        not (repo / namespace / "知识导航.md").exists()
        and (repo / namespace / "00-知识库首页.md").exists()
    ):
        return
    files = git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z").stdout
    content_root = _nav_root(repo, namespace)
    prefix = namespace + "/"
    groups = {
        name: []
        for name in [
            "开发与 AI 规范",
            "经验与技术沉淀",
            "问题排查与 Bug",
            "日报周报",
            "工作模板",
            "项目与其他资料",
        ]
    }
    for raw in files.split(b"\0"):
        if not raw:
            continue
        name = raw.decode("utf-8")
        if excluded(name) or not (repo / name).is_file() or (repo / name).is_symlink():
            continue
        if prefix:
            if not name.startswith(prefix):
                continue
            name = name[len(prefix) :]
        if not name.endswith(".md") or name in ("知识导航.md", "同步使用说明.md"):
            continue
        groups[_file_group(name)].append(name)
    lines = [
        "# DevPilot知识库 · 分类导航",
        "",
        "保留原有 Obsidian 目录与双链；本页提供可在 Gitee 中打开的普通 Markdown 链接。",
        "",
        "[同步与冲突处理说明](同步使用说明.md)",
        "",
    ]
    for title, names in groups.items():
        lines.extend([f"## {title}（{len(names)}）", ""])
        for name in sorted(set(names), key=str.casefold):
            label = name[:-3].replace("[", r"\[").replace("]", r"\]")
            lines.append(f"- [{label}]({quote(name, safe='/')})")
        lines.append("")
    target = content_root / "知识导航.md"
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise SyncError("Navigation destination must be a regular file")
    generated = "\n".join(lines)
    digest = hashlib.sha256(generated.encode("utf-8")).hexdigest()
    begin = "<!-- DEVPILOT_NAV_BEGIN sha256:"
    end = "<!-- DEVPILOT_NAV_END -->"
    block = begin + digest + " -->\n" + generated + "\n" + end
    content = _nav_content(target, block, generated)
    previous = target.read_text(encoding="utf-8") if target.exists() else ""
    if previous != content:
        _atomic_write(target, content, content_root)


def excluded(name):
    path = Path(name)
    prohibited = {
        "账号管理",
        ".obsidian",
        "temp",
        ".trash",
        ".env",
        ".ssh",
        "node_modules",
        "__pycache__",
    }
    return (
        any(
            part.casefold() in prohibited or part.casefold().startswith(".env.")
            for part in path.parts
        )
        or path.suffix.lower() in {".pem", ".key", ".pfx", ".p12", ".kdbx", ".log", ".tmp"}
        or path.name.casefold() in {"credentials.json", "secrets.json"}
        or path.name.casefold().startswith(("id_rsa", "id_ed25519"))
    )


def _scan_entries(entries, tree, binary_exts):
    objects = {}
    seen_paths = {}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        fields = metadata.split()
        mode, oid = fields[0], fields[2] if tree else fields[1]
        name = raw_name.decode("utf-8")
        parts = name.split("/")
        if not parts or any(
            not part
            or part in (".", "..")
            or part.casefold() == ".git"
            or part.endswith((".", " "))
            or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
            or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", part, re.I)
            for part in parts
        ):
            raise SyncError("Filename is not safe for Windows synchronization: " + name)
        for count in range(1, len(parts) + 1):
            prefix = "/".join(parts[:count])
            canonical = seen_paths.setdefault(prefix.casefold(), prefix)
            if canonical != prefix:
                raise SyncError("Case-insensitive filename collision: " + name)
        if excluded(name):
            raise SyncError("Excluded path is tracked: " + name)
        if mode not in (b"100644", b"100755"):
            raise SyncError("Only regular files may be synchronized: " + name)
        if Path(name).suffix.casefold() in binary_exts:
            continue
        objects.setdefault(oid, []).append(name)
    return objects


def check_secrets(repo, tree=None):
    if tree is None:
        entries = git(repo, "ls-files", "--stage", "-z").stdout
    else:
        entries = git(repo, "ls-tree", "-r", "-z", tree).stdout
    objects = {}
    binary_exts = {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".avif",
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".zip",
        ".7z",
        ".rar",
        ".mp4",
        ".mov",
        ".mp3",
        ".wav",
        ".woff",
        ".woff2",
        ".ttf",
        ".exe",
        ".dll",
    }
    objects = _scan_entries(entries, tree, binary_exts)
    if not objects:
        return
    sizes = git(repo, "cat-file", "--batch-check", input_data=b"\n".join(objects) + b"\n").stdout
    total = 0
    for row in sizes.splitlines():
        oid, kind, length = row.split()
        size = int(length)
        if kind != b"blob" or size > 8 * 1024 * 1024:
            raise SyncError(
                "Large or unexpected text object requires manual review: " + objects[oid][0]
            )
        total += size
    if total > 64 * 1024 * 1024:
        raise SyncError("Text scan exceeds 64 MiB; review the repository before synchronization")
    payload = git(repo, "cat-file", "--batch", input_data=b"\n".join(objects) + b"\n").stdout
    offset = 0
    for oid, names in objects.items():
        end = payload.index(b"\n", offset)
        header = payload[offset:end].split()
        if len(header) != 3 or header[0] != oid or header[1] != b"blob":
            raise SyncError("Unexpected Git object while checking files")
        size = int(header[2])
        data = payload[end + 1 : end + 1 + size]
        offset = end + 1 + size + 1
        if b"\0" in data:
            continue
        if sensitive_text(data.decode("utf-8", errors="replace")):
            raise SyncError("Potential credential detected; review locally: " + names[0])


def _validate_sync_repo(repo, branch, expected_repository):
    if git(repo, "rev-parse", "--show-toplevel").stdout.decode().strip() != str(repo):
        # Resolve case and separators on Windows before rejecting.
        root = Path(git(repo, "rev-parse", "--show-toplevel").stdout.decode().strip()).resolve()
        if root != repo:
            raise SyncError("Unexpected Git root")
    current = git(repo, "branch", "--show-current").stdout.decode().strip()
    if current != branch:
        raise SyncError("Expected branch " + branch + ", found " + current)
    expected_repository = expected_repository or default_repository()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", expected_repository):
        raise SyncError("Unsupported repository")
    try:
        allowed_remotes = set(knowledge_remotes(expected_repository))
    except (TypeError, ValueError) as exc:
        raise SyncError(str(exc)) from None
    if not allowed_remotes:
        raise SyncError("No remote is explicitly allowed for this repository")
    for option in ((), ("--push",)):
        urls = (
            git(repo, "remote", "get-url", *option, "--all", "origin").stdout.decode().splitlines()
        )
        if not urls or any(url not in allowed_remotes for url in urls):
            raise SyncError("Origin must point to the explicitly allowed knowledge repository")
    if git(repo, "ls-files", "-u").stdout:
        raise SyncError("Unresolved conflicts already exist")
    for state in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD"):
        location = git(repo, "rev-parse", "--git-path", state).stdout.decode().strip()
        location = Path(location)
        if (location if location.is_absolute() else repo / location).exists():
            raise SyncError("An existing Git operation must be finished first")


def _merge_remote(repo, scratch, branch):
    git(repo, "worktree", "add", "--detach", str(scratch), "HEAD")
    merged = git(scratch, "merge", "--no-edit", "--no-stat", "origin/" + branch, check=False)
    if merged.returncode:
        # Original documents and both commits are untouched. Keep the separate
        # conflict workspace for inspection; never abort a live Obsidian merge.
        raise SyncError(
            "Merge stopped; originals retained. Review merge workspace: " + str(scratch)
        )
    check_secrets(scratch, "HEAD")
    merged_head = git(scratch, "rev-parse", "HEAD").stdout.decode().strip()
    git(repo, "worktree", "remove", str(scratch))
    if git(repo, "status", "--porcelain").stdout:
        raise SyncError("Documents changed during synchronization; retained for the next run")
    git(repo, "merge", "--ff-only", "--no-edit", merged_head)
    git(repo, "push", "origin", "HEAD:" + branch)
    return git(repo, "rev-parse", "HEAD").stdout.decode().strip()


def _resume_merge(repo, scratch, branch):
    if not scratch.is_dir():
        raise SyncError("No retained merge workspace exists")
    common = git(scratch, "rev-parse", "--git-common-dir").stdout.decode().strip()
    common = Path(common)
    common = (common if common.is_absolute() else scratch / common).resolve()
    expected_common = git(repo, "rev-parse", "--git-common-dir").stdout.decode().strip()
    expected_common = Path(expected_common)
    expected_common = (
        expected_common if expected_common.is_absolute() else repo / expected_common
    ).resolve()
    if common != expected_common:
        raise SyncError("Retained merge workspace belongs to another repository")
    if git(repo, "status", "--porcelain").stdout or git(scratch, "status", "--porcelain").stdout:
        raise SyncError("Commit or preserve remaining edits in both workspaces before resuming")
    if git(scratch, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        raise SyncError("Finish and commit the retained merge before resuming")
    merged_head = git(scratch, "rev-parse", "HEAD").stdout.decode().strip()
    if git(repo, "merge-base", "--is-ancestor", "HEAD", merged_head, check=False).returncode:
        raise SyncError("Merge the live main branch into the retained workspace before resuming")
    check_secrets(repo, "HEAD")
    check_secrets(scratch, "HEAD")
    git(repo, "merge", "--ff-only", "--no-edit", merged_head)
    git(repo, "worktree", "remove", str(scratch))
    git(repo, "push", "origin", "HEAD:" + branch)
    return merged_head


def synchronize(
    repo, branch, state_dir, repo_id, resume_merge=False, expected_repository=None, namespace=None
):
    _validate_sync_repo(repo, branch, expected_repository)
    scratch = state_dir / (repo_id + "-merge")
    if scratch.is_symlink() or scratch.resolve().parent != state_dir.resolve():
        raise SyncError("Unexpected merge workspace location")
    if resume_merge:
        return _resume_merge(repo, scratch, branch)
    if namespace:
        check_namespace(repo, namespace)
    check_secrets(repo)
    navigation(repo, namespace or legacy_company())
    git(repo, "add", "--all")
    check_secrets(repo)
    if git(repo, "diff", "--cached", "--quiet", check=False).returncode:
        stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
        git(repo, "commit", "-m", "知识库同步：" + stamp)
    check_secrets(repo, "HEAD")
    if git(repo, "status", "--porcelain").stdout:
        raise SyncError("Documents changed after commit; retained for the next run")
    remote_head = git(repo, "ls-remote", "--heads", "origin", "refs/heads/" + branch).stdout
    if not remote_head:
        git(repo, "push", "-u", "origin", "HEAD:" + branch)
        return git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    git(repo, "fetch", "origin", "refs/heads/" + branch + ":refs/remotes/origin/" + branch)
    if namespace:
        check_namespace(repo, namespace, "origin/" + branch)
    check_secrets(repo, "origin/" + branch)
    if git(repo, "merge-base", "HEAD", "origin/" + branch, check=False).returncode:
        raise SyncError("Local and remote history must share an initial commit; reconcile manually")
    if scratch.exists():
        raise SyncError("Previous merge workspace requires review: " + str(scratch))
    return _merge_remote(repo, scratch, branch)


def check_namespace(repo, namespace, tree=None):
    names = (
        git(repo, "ls-tree", "-r", "--name-only", "-z", tree).stdout
        if tree
        else git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z").stdout
    )
    for raw in names.split(b"\0"):
        if not raw:
            continue
        name = raw.decode()
        top = name.split("/")[0]
        if top != namespace and name not in {"README.md", "00-知识库首页.md", ".gitignore"}:
            raise SyncError("Repository contains a different company or unsupported root file")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--branch", default="main", choices=["main"])
    parser.add_argument("--index-only", action="store_true")
    parser.add_argument("--check-staged", action="store_true")
    parser.add_argument("--resume-merge", action="store_true")
    args = parser.parse_args()
    repo = args.repo.resolve()
    if args.index_only:
        navigation(repo)
        return
    if args.check_staged:
        check_secrets(repo)
        sys.stdout.write(
            "Staged credential check passed (text patterns; binary attachments are not inspected).\n"
        )
        return
    state_dir = (
        Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/state")))
        / "DevPilotKnowledgeSync"
    )
    if state_dir.is_symlink() or repo == state_dir.resolve() or repo in state_dir.resolve().parents:
        raise SyncError("State directory must be outside the knowledge repository")
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        os.chmod(state_dir, 0o700)
    repo_id = hashlib.sha256(str(repo).encode()).hexdigest()[:16]
    lock_file = (state_dir / (repo_id + ".lock")).open("a+b")
    lock_file.seek(0)
    if os.name == "nt":
        import msvcrt

        if lock_file.read(1) == b"":
            lock_file.write(b"0")
            lock_file.flush()
        lock_file.seek(0)
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            sys.stdout.write("Another synchronization is running.\n")
            lock_file.close()
            raise SystemExit(3) from None
    else:
        import fcntl

        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.stdout.write("Another synchronization is running.\n")
            lock_file.close()
            raise SystemExit(3) from None
    report = {"time": dt.datetime.now().astimezone().isoformat(), "repo": str(repo)}
    try:
        report.update(
            status="ok",
            commit=synchronize(repo, args.branch, state_dir, repo_id, args.resume_merge),
        )
        sys.stdout.write("Knowledge synchronization completed: " + report["commit"] + "\n")
    except (SyncError, OSError) as exc:
        report.update(status="failed", error=str(exc))
        sys.stderr.write("Synchronization stopped: " + str(exc) + "\n")
        raise SystemExit(1) from None
    finally:
        (state_dir / (repo_id + "-last-run.json")).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        lock_file.close()


if __name__ == "__main__":
    main()

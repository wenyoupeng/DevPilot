"""Seed the versioned demo knowledge corpus into per-company library directories."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sys
import tempfile
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from devpilot.auth.store import AuthStore
from devpilot.config import install_env_aliases, legacy_company, setting
from devpilot.knowledge.vectors import BailianUnavailable

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS_ROOT = REPO_ROOT / "demo_data" / "kb"
MANIFEST_NAME = ".demo-seed-manifest.json"
DEMO_COMPANIES = ("acme-travel", "acme-hotel")
DEMO_PROJECTS = {
    "acme-travel": {
        "order-core": "order-core",
        "gateway-infra": "gateway-infra",
        "devpilot-arch": "devpilot-arch",
    },
    "acme-hotel": {
        "pms-sync": "pms-sync",
        "settlement": "settlement",
    },
}
OPTIONAL_VECTOR_MODULES = {"pymilvus", "milvus_lite", "jieba"}


class SeedError(RuntimeError):
    """A user-correctable seeding failure."""


class IndexingUnavailable(RuntimeError):
    """Vector indexing is legitimately unavailable in the local runtime."""


@dataclass
class CorpusDocument:
    path: str
    data: bytes
    sha256: str


@dataclass
class SeedResult:
    company: str
    library: Path
    corpus: Path
    validated: int = 0
    written: int = 0
    skipped: int = 0
    removed: int = 0
    warnings: list[str] = field(default_factory=list)
    index_status: str = "not-requested"
    index_stats: dict[str, int] = field(default_factory=dict)


@dataclass
class SeedRun:
    registered: list[str] = field(default_factory=list)
    admin_user: str = ""
    results: list[SeedResult] = field(default_factory=list)


def posix_import_shim() -> None:
    """Provide the import-time fcntl surface on Windows for validation-only use.

    The production knowledge runtime is POSIX because it uses dir_fd/O_NOFOLLOW.
    This shim only lets the CLI import validation code on a Windows development
    machine; vector indexing is still refused on non-POSIX platforms below.
    """
    if os.name == "posix" or "fcntl" in sys.modules:
        return
    fcntl = types.ModuleType("fcntl")
    for name, value in {
        "LOCK_EX": 0,
        "LOCK_NB": 0,
        "LOCK_UN": 0,
        "flock": lambda *args, **kwargs: None,
    }.items():
        setattr(fcntl, name, value)
    sys.modules["fcntl"] = fcntl


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def demo_company_info(company: str) -> dict[str, Any]:
    if company not in DEMO_PROJECTS:
        raise SeedError(f"未知演示公司: {company}")
    return {"name": company, "projects": dict(DEMO_PROJECTS[company])}


def validate_markdown(info: dict[str, Any], path: str, content: str) -> None:
    posix_import_shim()
    from devpilot.knowledge.tenants import Tenants

    Tenants.validate(info, path, content)


def validate_relative_markdown_path(path: str) -> None:
    posix_import_shim()
    from devpilot.knowledge.core import parts

    try:
        parts(path)
    except ValueError as exc:
        raise SeedError(f"演示清单包含非法知识路径 {path!r}") from exc


def load_corpus(company: str, corpus_root: Path) -> tuple[Path, bool, dict[str, CorpusDocument]]:
    """Read and validate one company corpus before any library file is touched."""
    source = corpus_root / company
    if not source.exists():
        return source, False, {}
    if source.is_symlink() or not source.is_dir():
        raise SeedError(f"演示语料路径不是普通目录: {source}")

    documents: dict[str, CorpusDocument] = {}
    errors: list[str] = []
    for item in sorted(source.rglob("*")):
        if item.is_symlink():
            errors.append(f"{item.relative_to(source).as_posix()}: 不允许符号链接")
            continue
        if item.is_dir():
            continue
        relative = item.relative_to(source).as_posix()
        if item.suffix.lower() != ".md":
            errors.append(relative + ": 演示语料只允许 Markdown 文件")
            continue
        try:
            data = item.read_bytes()
            text = data.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(relative + f": 读取或 UTF-8 解码失败: {exc}")
            continue
        documents[relative] = CorpusDocument(relative, data, sha256_bytes(data))
        if "\r" in text:
            errors.append(relative + ": 请使用 LF 行尾（仓库 .gitattributes 为 eol=lf）")
            continue
        try:
            validate_markdown(demo_company_info(company), relative, text)
        except (SeedError, ValueError) as exc:
            errors.append(relative + f": {exc}")

    if errors:
        detail = "\n".join("  - " + error for error in errors)
        raise SeedError(f"演示语料校验失败，未写入 {company}:\n{detail}")
    return source, True, documents


def read_manifest(library: Path, company: str) -> dict[str, str]:
    path = library / MANIFEST_NAME
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SeedError(f"演示清单无法读取，为避免误删非演示文件已停止: {path}: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("version") != 1 or raw.get("company") != company:
        raise SeedError(f"演示清单格式或公司不匹配，为避免误删非演示文件已停止: {path}")
    files = raw.get("files")
    if not isinstance(files, dict):
        raise SeedError(f"演示清单缺少 files 对象: {path}")
    result: dict[str, str] = {}
    for relative, item in files.items():
        if (
            not isinstance(relative, str)
            or not isinstance(item, dict)
            or not isinstance(item.get("sha256"), str)
        ):
            raise SeedError(f"演示清单条目格式无效: {path}: {relative!r}")
        digest = item["sha256"]
        if not digest or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise SeedError(f"演示清单 SHA256 无效: {path}: {relative!r}")
        validate_relative_markdown_path(relative)
        result[relative] = digest
    return result


def target_path(library: Path, relative: str) -> Path:
    return library.joinpath(*relative.split("/"))


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".demo-seed-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def write_manifest(library: Path, company: str, documents: dict[str, CorpusDocument]) -> None:
    payload = {
        "version": 1,
        "company": company,
        "files": {
            path: {"sha256": document.sha256, "bytes": len(document.data)}
            for path, document in sorted(documents.items())
        },
    }
    atomic_write(
        library / MANIFEST_NAME, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode()
    )


def _plan_writes(
    documents: dict[str, CorpusDocument],
    library: Path,
    previous: dict,
    result: SeedResult,
) -> tuple[list[str], list[CorpusDocument]]:
    conflicts: list[str] = []
    planned_writes: list[CorpusDocument] = []
    for relative, document in sorted(documents.items()):
        target = target_path(library, relative)
        if target.is_symlink() or (target.exists() and not target.is_file()):
            conflicts.append(relative + ": 目标不是普通文件，拒绝覆盖")
            continue
        if target.exists():
            current_sha = sha256_file(target)
            if current_sha == document.sha256:
                result.skipped += 1
                continue
            if relative not in previous:
                conflicts.append(relative + ": 目标已存在且不在演示清单中，拒绝覆盖非演示文件")
                continue
        planned_writes.append(document)
    return conflicts, planned_writes


def copy_corpus(
    company: str,
    source: Path,
    source_exists: bool,
    documents: dict[str, CorpusDocument],
    library: Path,
) -> SeedResult:
    """Mirror validated Markdown into one company library without touching unmanaged files."""
    result = SeedResult(company=company, library=library, corpus=source, validated=len(documents))
    previous = read_manifest(library, company) if (library / MANIFEST_NAME).exists() else {}
    if not source_exists and not previous:
        result.warnings.append("语料目录不存在且没有既有演示清单；未创建或修改公司库")
        return result

    conflicts, planned_writes = _plan_writes(documents, library, previous, result)

    stale = sorted(set(previous) - set(documents))
    for relative in stale:
        target = target_path(library, relative)
        if target.is_symlink() or (target.exists() and not target.is_file()):
            conflicts.append(relative + ": 过期演示路径不是普通文件，拒绝删除")
    if conflicts:
        detail = "\n".join("  - " + item for item in conflicts)
        raise SeedError(f"{company} 存在文件归属冲突，未执行任何复制或删除:\n{detail}")

    for document in planned_writes:
        atomic_write(target_path(library, document.path), document.data)
        result.written += 1
    for relative in stale:
        target = target_path(library, relative)
        if target.exists():
            target.unlink()
            result.removed += 1
    library.mkdir(parents=True, exist_ok=True)
    write_manifest(library, company, documents)
    return result


def default_company_library_root(library_root: Path | None) -> Path:
    """Resolve the runtime root of the legacy/default company.

    --library-root is intentionally the parent containing per-company directories.
    Environment DEVPILOT_ROOT/KB_ROOT keeps the server meaning: the default
    company's root itself (normally /var/lib/devpilot/library/acme-travel).
    """
    default_company = str(legacy_company())
    if library_root is not None:
        return (library_root.expanduser() / default_company).resolve()
    configured = str(setting("ROOT", "/var/lib/devpilot/library/" + default_company))
    return Path(configured).expanduser().resolve()


def registered_library_root(default_root: Path, company: str) -> Path:
    """Same physical-root rule as Tenants._registered_library."""
    return default_root if company == legacy_company() else default_root.parent / company


def choose_admin(store: AuthStore, requested: str) -> str:
    users = store.users()
    if requested:
        row = next((user for user in users if user["username"] == requested.strip().lower()), None)
        if not row or row["role"] != "admin" or not row["enabled"] or row["identity_version"] != 1:
            raise SeedError(f"指定账号不是已启用的平台管理员: {requested}")
        return str(row["username"])
    row = next(
        (
            user
            for user in users
            if user["role"] == "admin" and user["enabled"] and user["identity_version"] == 1
        ),
        None,
    )
    if not row:
        raise SeedError(
            "状态库中没有已启用的平台管理员；请先创建 admin，或用 --admin-user 指定有效账号"
        )
    return str(row["username"])


def register_demo_companies(state: Path, requested_admin: str) -> tuple[list[str], str]:
    auth_file = setting("AUTH_FILE", "/etc/devpilot/auth.json")
    store = AuthStore(state, auth_file)
    actor = choose_admin(store, requested_admin)
    for company in DEMO_COMPANIES:
        store.configure_company(actor, company, dict(DEMO_PROJECTS[company]))
    return list(DEMO_COMPANIES), actor


def build_company_index(
    default_root: Path, state: Path, company: str, rebuild: bool
) -> dict[str, int]:
    if os.name != "posix":
        raise IndexingUnavailable(
            "向量索引依赖 POSIX dir_fd/O_NOFOLLOW 知识库运行时；当前平台仅执行复制与注册"
        )
    posix_import_shim()
    os.environ["KB_STATE"] = str(state)
    from devpilot.knowledge import vectors
    from devpilot.knowledge.core import Knowledge
    from devpilot.knowledge.retrieval import company_config

    info = demo_company_info(company)
    root = registered_library_root(default_root, company)
    kb = Knowledge(
        root,
        state,
        enforce_quota=False,
        allowed_projects=set(info["projects"].values()),
        shared_read=True,
    )
    # Knowledge.company is a runtime annotation added by Tenants; keep the same shape here.
    kb.__dict__["company"] = company
    stats = vectors.build_index(kb, company, company_config(company), rebuild)
    return {key: int(value) for key, value in stats.items() if isinstance(value, int)}


def _index_one_result(result, default_root, state, force) -> None:
    if not result.library.is_dir():
        result.index_status = "skipped-no-library"
        result.warnings.append("公司库不存在，未执行向量索引")
        return
    try:
        result.index_stats = build_company_index(default_root, state, result.company, force)
    except BailianUnavailable as exc:
        result.index_status = "skipped-no-bailian-key"
        result.warnings.append(f"向量索引跳过：{exc}；SQLite FTS5 懒加载回退仍可服务检索")
    except IndexingUnavailable as exc:
        result.index_status = "skipped-unavailable-runtime"
        result.warnings.append(f"向量索引跳过：{exc}；SQLite FTS5 懒加载回退仍可服务检索")
    except ModuleNotFoundError as exc:
        if exc.name not in OPTIONAL_VECTOR_MODULES:
            raise
        result.index_status = "skipped-missing-vector-extra"
        result.warnings.append(
            f"向量索引跳过：缺少可选依赖 {exc.name}；SQLite FTS5 懒加载回退仍可服务检索"
        )
    else:
        result.index_status = "rebuilt" if force else "indexed"


def seed_demo(
    companies: list[str],
    library_root: Path | None,
    state: Path,
    corpus_root: Path | None = None,
    register: bool = False,
    admin_user: str = "",
    skip_index: bool = False,
    force: bool = False,
) -> SeedRun:
    unknown = sorted(set(companies) - set(DEMO_COMPANIES))
    if unknown:
        raise SeedError("未知演示公司: " + ", ".join(unknown))
    selected = list(dict.fromkeys(companies))
    corpus_root = CORPUS_ROOT if corpus_root is None else corpus_root
    default_root = default_company_library_root(library_root)

    corpora: dict[str, tuple[Path, bool, dict[str, CorpusDocument]]] = {}
    for company in selected:
        corpora[company] = load_corpus(company, corpus_root)

    run = SeedRun()
    if register:
        run.registered, run.admin_user = register_demo_companies(state, admin_user)

    for company in selected:
        source, source_exists, documents = corpora[company]
        library = registered_library_root(default_root, company)
        run.results.append(copy_corpus(company, source, source_exists, documents, library))

    if skip_index:
        for result in run.results:
            result.index_status = "skipped-by-option"
        return run

    for result in run.results:
        _index_one_result(result, default_root, state, force)
    return run


def selected_companies(value: str) -> list[str]:
    return list(DEMO_COMPANIES) if value == "all" else [value]


def build_parser() -> argparse.ArgumentParser:
    default_company = legacy_company()
    parser = argparse.ArgumentParser(
        description="把 demo_data/kb 中的演示知识语料幂等镜像到公司知识库，并按标准链路触发向量索引。",
        epilog=(
            "路径语义：--library-root 指“每公司目录的父目录”，例如 /var/lib/devpilot/library；"
            f"脚本先推出默认公司根 <父目录>/{default_company}，再按 Tenants._registered_library 规则解析。"
            "省略该参数时，DEVPILOT_ROOT/KB_ROOT 保持服务端语义，即默认公司根本身"
            f"（默认 /var/lib/devpilot/library/{default_company}）。"
            "--force 只表示重建向量索引，不会授权覆盖未纳入演示清单的文件。"
        ),
    )
    parser.add_argument("--company", choices=[*DEMO_COMPANIES, "all"], default="all")
    parser.add_argument(
        "--library-root", type=Path, help="每公司知识库目录的父目录；不是默认公司目录本身"
    )
    parser.add_argument(
        "--state", type=Path, help="DEVPILOT_STATE/KB_STATE 状态目录，默认 /var/lib/devpilot"
    )
    parser.add_argument(
        "--skip-index", action="store_true", help="只复制语料/注册公司，不执行向量索引"
    )
    parser.add_argument(
        "--force", action="store_true", help="索引阶段执行 rebuild；文件复制仍按 SHA256 幂等"
    )
    parser.add_argument(
        "--register", action="store_true", help="同时登记/更新两个演示公司及项目别名映射"
    )
    parser.add_argument(
        "--admin-user", default="", help="执行登记的平台管理员；默认选择状态库中第一个已启用 admin"
    )
    return parser


def print_run(run: SeedRun, state: Path) -> None:
    if run.registered:
        print(
            f"registration: companies={','.join(run.registered)} admin={run.admin_user} state={state}"
        )
    for result in run.results:
        print(
            f"[{result.company}] library={result.library} corpus={result.corpus} "
            f"validated={result.validated} written={result.written} skipped={result.skipped} removed={result.removed}"
        )
        for warning in result.warnings:
            print(f"[{result.company}] WARNING {warning}")
        if result.index_status in {"indexed", "rebuilt"}:
            print(f"[{result.company}] index={result.index_status} stats={result.index_stats}")
        elif result.index_status != "not-requested":
            print(f"[{result.company}] index={result.index_status}")


def main(argv: list[str] | None = None) -> int:
    install_env_aliases()
    args = build_parser().parse_args(argv)
    state = (args.state or Path(setting("STATE", "/var/lib/devpilot"))).expanduser().resolve()
    try:
        run = seed_demo(
            selected_companies(args.company),
            args.library_root,
            state,
            register=args.register,
            admin_user=args.admin_user,
            skip_index=args.skip_index,
            force=args.force,
        )
    except (SeedError, ValueError, OSError) as exc:
        print(f"seed_demo_kb: error: {exc}", file=sys.stderr)
        return 2
    print_run(run, state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

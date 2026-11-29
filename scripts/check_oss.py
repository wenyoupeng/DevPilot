"""Scan the public DevPilot source candidate or an exported snapshot."""

import argparse
import json
import re
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
DEMO_SCREENSHOTS = {"docs/assets/demo-qa.png", "docs/assets/demo-rd.png"}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PUBLIC_FILES = {
    ".dockerignore",
    ".env.example",
    ".gitattributes",
    ".github/workflows/ci.yml",
    ".gitignore",
    ".pre-commit-config.yaml",
    "AGENTS.md",
    "Dockerfile",
    "LICENSE",
    "README.md",
    "docker-compose.yml",
    "pyproject.toml",
    "sgconfig.yml",
    "skills-lock.json",
}
PUBLIC_DIRECTORIES = (
    "config/",
    "docs/",
    "eval/",
    "JobWorker/",
    "ops/",
    "rules/",
    "scripts/",
    "src/",
    "tests/",
    "tools/agent_demo/",
)
PRIVATE_DIRECTORIES = (
    "eval/测试集/private/",
    "eval/报告/",
    "ops/linux/legacy/",
    "src/wen_ai_workspace/employees/",
    "tests/fixtures/private/",
)
PRIVATE_PARTS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".promptfoo",
    ".release",
    "runtime",
    "node_modules",
    "integration-fixtures",
    "logs",
    "htmlcov",
    ".cache",
    ".tox",
    ".nox",
    "dist",
    "build",
}
PRIVATE_NAMES = {
    ".oss-private-terms",
    "auth.json",
    "initial-admin.json",
    "credentials.json",
    "credentials.toml",
    "client-secrets.json",
    "worker-auth.json",
    "storage-state.json",
    "session-state.json",
    "boss-session.json",
    "boss-employee.md",
    "boss_session_export.py",
    "probe_boss_local.py",
    "employees.js",
    "kb-employee.service",
    "install-boss-employee.sh",
    "test_employees.py",
    "test_judge.py",
    "eval-acceptance-2026-10-22.md",
    "index-tasks-plan-review.md",
    "verification.md",
    "retrieval-upgrade-plan.md",
    "知识要点.md",
    "知识要点-20261117完整整合-远端未核验.md",
    "研发组开发验收.md",
    "product_todo_titles.txt",
    "候选集.jsonl",
    "候选集-v3.jsonl",
    "生成状态.json",
    "v2清洗报告.json",
    "v3候选预筛报告.json",
}


def is_public(name: str) -> bool:
    parts = PurePosixPath(name).parts
    if not parts or name.startswith(PRIVATE_DIRECTORIES) or PRIVATE_PARTS.intersection(parts):
        return False
    leaf = parts[-1]
    if (
        leaf in PRIVATE_NAMES
        or (leaf.startswith(".env") and leaf != ".env.example")
        or leaf.endswith((".local.json", ".log", ".pem", ".key", ".sqlite", ".sqlite3", ".db", ".pyc"))
        or ".log." in leaf
    ):
        return False
    return name in PUBLIC_FILES or name.startswith(PUBLIC_DIRECTORIES)


def git_files(root: Path) -> list[str]:
    tracked = subprocess.run(
        ["git", "ls-files", "--cached", "-z"], cwd=root, check=True, capture_output=True
    ).stdout.decode("utf-8")
    return sorted(set(tracked.split("\0")) - {""})


def source_files(root: Path, *, exported: bool = False, strict: bool = False) -> list[str]:
    if not exported:
        tracked = git_files(root)
        names = [name for name in tracked if is_public(name)]
        if strict and len(names) != len(tracked):
            raise ValueError(f"{len(tracked) - len(names)} tracked files are outside the public allowlist")
        return names
    if (root / ".git").exists():
        raise ValueError("An exported snapshot must not include a Git directory")
    names = []
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ValueError(f"{name}: exported snapshots must contain regular files and directories")
        if path.is_file():
            if not is_public(name):
                raise ValueError(f"{name}: outside the public allowlist")
            names.append(name)
    return sorted(names)


def searchable(text: str) -> str:
    decoded = re.sub(r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match[1], 16)), unquote(text))
    return (text + "\n" + decoded).casefold()


def validate_demo_screenshot(name: str, source: bytes) -> None:
    if not source.startswith(PNG_SIGNATURE) or len(source) > 5 * 1024**2:
        raise ValueError(f"{name}: expected a PNG screenshot of at most 5 MiB")
    offset = len(PNG_SIGNATURE)
    has_image_data = False
    while offset + 12 <= len(source):
        size, kind = struct.unpack_from(">I4s", source, offset)
        end = offset + 8 + size
        if end + 4 > len(source):
            break
        checksum = struct.unpack_from(">I", source, end)[0]
        if checksum != zlib.crc32(source[offset + 4 : end]):
            raise ValueError(f"{name}: invalid PNG chunk checksum")
        if offset == len(PNG_SIGNATURE):
            if kind != b"IHDR" or size != 13 or struct.unpack_from(">II", source, offset + 8) != (1440, 900):
                raise ValueError(f"{name}: expected a 1440x900 PNG screenshot")
        elif kind == b"IDAT":
            has_image_data = True
        elif kind == b"IEND" and size == 0 and has_image_data and end + 4 == len(source):
            return
        elif kind != b"sRGB" or size != 1 or has_image_data:
            raise ValueError(f"{name}: unsupported PNG chunk or metadata")
        offset = end + 4
    raise ValueError(f"{name}: incomplete PNG screenshot")


def scan_terms(name: str, source: bytes, terms: list[str]) -> int:
    is_demo_screenshot = name in DEMO_SCREENSHOTS
    findings = 0
    if terms and any(term in searchable(name) for term in terms):
        print("Sensitive term in a file path (path suppressed).")
        name = "[redacted path]"
        findings = 1
    if is_demo_screenshot:
        validate_demo_screenshot(name, source)
        return findings
    if b"\0" in source:
        raise ValueError(f"{name}: binary asset requires separate review")
    for number, line in enumerate(source.decode("utf-8-sig").splitlines(), start=1):
        if terms:
            normalized = searchable(line)
            if any(term in normalized for term in terms):
                print(f"{name}:{number}: sensitive term")
                findings += 1
    return findings


def checked_source(root: Path, name: str) -> bytes:
    source = root.joinpath(*PurePosixPath(name).parts)
    if source.resolve() != source or not source.is_file():
        raise ValueError(f"{name}: expected a regular public source file")
    return source.read_bytes()


def run_gitleaks(executable: str, tree: Path, report: Path) -> int:
    command = shutil.which(executable)
    if command is None:
        raise FileNotFoundError(f"Gitleaks executable not found: {executable}")
    completed = subprocess.run(
        [
            str(Path(command).resolve()),
            "dir",
            str(tree),
            "--no-banner",
            "--redact=100",
            "--report-format=json",
            f"--report-path={report}",
            "--exit-code=21",
        ],
        cwd=tree,
        capture_output=True,
        check=False,
    )
    if completed.returncode not in (0, 21):
        raise ValueError(f"Gitleaks failed with exit code {completed.returncode}")
    findings = json.loads(report.read_text(encoding="utf-8-sig")) if report.is_file() else []
    if completed.returncode == 21 and not findings:
        raise ValueError("Gitleaks reported findings without a readable report")
    for finding in findings:
        name = Path(finding["File"]).resolve().relative_to(tree).as_posix()
        print(f"{name}:{finding['StartLine']}: Gitleaks {finding['RuleID']}")
    return len(findings)


def read_terms(path: Path) -> list[str]:
    terms = [line.strip().casefold() for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if not terms:
        raise ValueError("The private terms file must contain at least one review term")
    return terms


def scan(root: Path, names: list[str], terms: list[str], executable: str) -> dict[str, int]:
    if not names:
        raise ValueError("No public source files found")
    matches = 0
    with TemporaryDirectory(prefix="devpilot-oss-scan-") as temporary:
        tree = Path(temporary).resolve() / "source"
        for name in names:
            source = checked_source(root, name)
            matches += scan_terms(name, source, terms)
            target = tree.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source)
        secrets = run_gitleaks(executable, tree, Path(temporary).resolve() / "gitleaks.json")
    return {
        "public_files": len(names),
        "private_terms": len(terms),
        "sensitive_matches": matches,
        "gitleaks_findings": secrets,
    }


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--list", action="store_true", help="Print the public file list")
    cli.add_argument("--root", type=Path, help="Scan an exported snapshot without Git metadata")
    cli.add_argument("--terms-file", type=Path, help="Private UTF-8 file with one term per line")
    cli.add_argument(
        "--public-ci", action="store_true", help="Run the public allowlist and Gitleaks checks without private terms"
    )
    cli.add_argument("--strict", action="store_true", help="Require all tracked files to be public")
    cli.add_argument("--gitleaks", default="gitleaks", help="Gitleaks executable")
    args = cli.parse_args()
    try:
        root = args.root.resolve(strict=True) if args.root else ROOT
        names = source_files(root, exported=args.root is not None, strict=args.strict)
        if args.list:
            print("\n".join(names))
            return 0
        if not args.terms_file and not args.public_ci:
            cli.error("provide --terms-file, or use --public-ci for the public scan")
        terms = read_terms(args.terms_file) if args.terms_file else []
        report = scan(root, names, terms, args.gitleaks)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Public source scan could not complete: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return int(bool(report["sensitive_matches"] or report["gitleaks_findings"]))


if __name__ == "__main__":
    raise SystemExit(main())

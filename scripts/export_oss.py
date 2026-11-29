"""Export the staged public source tree, audit it, then publish it to a clean directory."""

import argparse
import json
import os
import subprocess
import sys
import tarfile
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from check_oss import ROOT, is_public, read_terms, scan, source_files


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def index_snapshot() -> tuple[str, list[str]]:
    tree = git("write-tree").decode("ascii").strip()
    entries = git("ls-tree", "-r", "-z", tree).decode("utf-8").split("\0")
    names = []
    for entry in filter(None, entries):
        metadata, name = entry.split("\t", 1)
        if is_public(name):
            if metadata.split()[0] not in {"100644", "100755"}:
                raise ValueError(f"{name}: only regular Git blobs can be exported")
            names.append(name)
    if not names:
        raise ValueError("The Git index contains no public source files")
    return tree, sorted(names)


def destination(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError("The output directory must not be a symlink")
    target = path.resolve()
    if target == ROOT or ROOT in target.parents:
        raise ValueError("The output directory must be outside the source checkout")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("The output directory must be new or empty")
    return target


def export(target: Path, terms_file: Path, executable: str) -> dict[str, int | str]:
    branch = git("symbolic-ref", "--short", "HEAD").decode("utf-8").strip()
    tree, names = index_snapshot()
    terms = read_terms(terms_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".devpilot-export-", dir=target.parent) as temporary:
        snapshot = Path(temporary).resolve() / "source"
        snapshot.mkdir()
        archive = git("archive", "--format=tar", tree)
        wanted = set(names)
        with tarfile.open(fileobj=BytesIO(archive), mode="r:") as source:
            public = [member for member in source.getmembers() if member.name in wanted and member.isfile()]
            if {member.name for member in public} != wanted:
                raise ValueError("Git archive differs from the indexed public file list")
            source.extractall(snapshot, members=public, filter="data")
        exported = source_files(snapshot, exported=True)
        if exported != names:
            raise ValueError("Exported files differ from the indexed public file list")
        audit = scan(snapshot, exported, terms, executable)
        if audit["sensitive_matches"] or audit["gitleaks_findings"]:
            raise ValueError(f"Export blocked by the public source audit: {audit}")
        if target.exists():
            target.rmdir()
        os.rename(snapshot, target)
    return {**audit, "branch": branch, "index_tree": tree, "destination": str(target)}


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path, help="New or empty directory outside the source checkout")
    cli.add_argument("--terms-file", type=Path, required=True, help="Private UTF-8 terms file outside the export")
    cli.add_argument("--gitleaks", default="gitleaks", help="Gitleaks executable")
    args = cli.parse_args()
    try:
        report = export(destination(args.output), args.terms_file.resolve(strict=True), args.gitleaks)
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as error:
        print(f"Public export failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Move tracked business content into its organization namespace, preserving Git history."""

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

repo = Path(r"D:\Work\obsidianPath\中旅知识库").resolve()
organization = repo / "acme-travel"
if organization.exists():
    raise SystemExit("Organization directory already exists; refusing to overwrite.")


def git(*args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


pending = git("status", "--porcelain", "-z")
if pending not in (b"", b" M .kb-sync/sync.py\0"):
    raise SystemExit("The working tree is not clean; review current edits before moving files.")
tracked = [name.decode("utf-8") for name in git("ls-files", "-z").split(b"\0") if name]
infrastructure = {".gitignore", ".gitattributes", ".kb-sync"}
business = [name for name in tracked if name.split("/")[0] not in infrastructure]
before = {name: hashlib.sha256((repo / name).read_bytes()).hexdigest() for name in business}
tops = sorted({name.split("/")[0] for name in business})
# Validate every absolute source and destination before any directory move.
for name in tops:
    source, destination = repo / name, organization / name
    if (
        source.is_symlink()
        or repo not in source.resolve().parents
        or repo not in destination.resolve().parents
    ):
        raise SystemExit("Unexpected move path: " + name)
organization.mkdir()
for name in tops:
    git("mv", "--", name, "acme-travel/" + name)
for name, digest in before.items():
    if hashlib.sha256((organization / name).read_bytes()).hexdigest() != digest:
        raise SystemExit("Moved content did not match its original: " + name)

# Root-qualified Obsidian links acquire the new organization prefix.
old_directories = {name for name in tops if (organization / name).is_dir()}
rewritten = 0
for name in business:
    path = organization / name
    if path.suffix.lower() != ".md" or path.name == "知识导航.md":
        continue
    old = path.read_text(encoding="utf-8")

    def update_link(match):
        body = match[1]
        first = body.lstrip("/").split("/", 1)[0]
        if "/" in body and first in old_directories:
            return "[[acme-travel/" + body.lstrip("/") + "]]"
        return match[0]

    new = re.sub(r"\[\[([^\]\n]+)\]\]", update_link, old)
    if new != old:
        path.write_text(new, encoding="utf-8", newline="\n")
        rewritten += 1

templates = repo / ".obsidian/templates.json"
if templates.is_file():
    settings = json.loads(templates.read_text(encoding="utf-8-sig"))
    folder = settings.get("folder", "")
    if folder == "模板" or folder.startswith("模板/"):
        backup = Path(r"E:\DevPilot\knowledge-sync\templates.before-organization.json")
        if backup.exists():
            raise SystemExit(
                "Template backup already exists; review before updating device settings."
            )
        shutil.copy2(templates, backup)
        settings["folder"] = "acme-travel/" + folder
        templates.write_text(
            json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

report = {
    "moved_files": len(business),
    "rewritten_wiki_documents": rewritten,
    "organization": str(organization),
    "original_hashes": before,
}
Path(r"E:\DevPilot\knowledge-sync\organization-move-report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(
    json.dumps(
        {key: value for key, value in report.items() if key != "original_hashes"},
        ensure_ascii=False,
    )
)

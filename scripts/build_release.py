"""Build an explicit source-only release and root launcher with embedded hashes."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".release"


def build(employees=False, skills=False):
    OUT.mkdir(exist_ok=True)
    files = {}
    for source in sorted((ROOT / "src/devpilot").rglob("*"), key=lambda path: path.as_posix()):
        if (
            not source.is_file()
            or "__pycache__" in source.parts
            or source.suffix not in {".py", ".html", ".css", ".js"}
        ):
            continue
        relative = source.relative_to(ROOT / "src").as_posix()
        files[relative] = source.read_text(encoding="utf-8").encode("utf-8")
    wrappers = {
        "server": "api.server",
        "ai_worker": "ai.worker",
        "ai_jobs": "ai.jobs",
        "kb": "knowledge.core",
        "admin_web": "api.admin",
        "admin_auth": "auth.store",
        "export_library": "knowledge.export",
        "index_tasks": "knowledge.index_tasks",
        "status_snapshot": "knowledge.status",
    }
    for name, target in wrappers.items():
        body = f"from devpilot.{target} import *\n"
        if name == "ai_worker":
            body += "if __name__ == '__main__': main()\n"
        if name == "export_library":
            body = "import runpy\nif __name__ == '__main__': runpy.run_module('devpilot.knowledge.export',run_name='__main__')\nelse:\n    from devpilot.knowledge.export import *\n"
        if name == "index_tasks":
            body = "import runpy\nif __name__ == '__main__': runpy.run_module('devpilot.knowledge.index_tasks',run_name='__main__')\nelse:\n    from devpilot.knowledge.index_tasks import *\n"
        files[name + ".py"] = body.encode()
    files["upgrade-workspace.sh"] = (
        (ROOT / "ops/linux/upgrade-workspace.sh").read_text(encoding="utf-8").encode()
    )
    files["devpilot.service"] = (
        (ROOT / "ops/linux/devpilot.service").read_text(encoding="utf-8").encode()
    )
    files["devpilot-ai.service"] = (
        (ROOT / "ops/linux/devpilot-ai.service").read_text(encoding="utf-8").encode()
    )
    files["devpilot-ai.conf"] = (
        (ROOT / "ops/linux/devpilot-ai.conf").read_text(encoding="utf-8").encode()
    )
    files["devpilot-indexing.conf"] = (
        (ROOT / "ops/linux/devpilot-indexing.conf").read_text(encoding="utf-8").encode()
    )
    files["devpilot-employee.service"] = (
        (ROOT / "ops/linux/devpilot-employee.service").read_text(encoding="utf-8").encode()
    )
    files["install-boss-employee.sh"] = (
        (ROOT / "ops/linux/install-boss-employee.sh").read_text(encoding="utf-8").encode()
    )
    files["install-skills.sh"] = (
        (ROOT / "ops/linux/install-skills.sh").read_text(encoding="utf-8").encode()
    )
    files["devpilot-skills-sync.service"] = (
        (ROOT / "ops/linux/devpilot-skills-sync.service").read_text(encoding="utf-8").encode()
    )
    for name in (
        "devpilot-proxy-control.service",
        "devpilot-proxy-control.socket",
        "install-proxy-control.sh",
    ):
        files[name] = (ROOT / "ops/linux" / name).read_text(encoding="utf-8").encode()
    for name in (
        "JobWorker/image-context/Dockerfile",
        "JobWorker/image-context/etc/passwd",
        "JobWorker/image-context/etc/group",
        "JobWorker/runtime-config.json",
        "JobWorker/devpilot-rd-worker.service",
        "JobWorker/devpilot-rd-proxy.service",
        "JobWorker/install-rd-worker.sh",
    ):
        files[name] = (ROOT / name).read_text(encoding="utf-8").encode()
    files["eval_archive.py"] = (
        (ROOT / "eval/脚本/lib/eval_archive.py").read_text(encoding="utf-8").encode()
    )
    manifest = {}
    for name, data in files.items():
        target = OUT / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        manifest[name] = hashlib.sha256(data).hexdigest()
    loader = (
        """import hashlib,os,pathlib,stat,subprocess,tempfile,shutil,sys
if sys.argv[1:] not in ([],['--prepare-skills-only']):raise ValueError('Invalid installer arguments')
manifest=MANIFEST
source=pathlib.Path('/opt/devpilot/workspace-release')
snapshot=pathlib.Path(tempfile.mkdtemp(prefix='devpilot-release-',dir='/var/tmp'))
os.chmod(snapshot,0o700)
configuration=None
config_paths=['/etc/systemd/system/devpilot-skills-sync.service','/etc/systemd/system/devpilot.service.d/70-skills.conf','/etc/systemd/system/devpilot-ai.service.d/70-skills.conf','/etc/kb-skills-sync/gitconfig','/etc/kb-skills-sync/credential-helper.py']
previous_sync=False
try:
    for name,digest in manifest.items():
        fd=os.open(source/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size>2*1024*1024:raise ValueError('Invalid release artifact')
            data=stream.read(2*1024*1024+1)
        if hashlib.sha256(data).hexdigest()!=digest:raise ValueError('Release hash mismatch: '+name)
        dest=snapshot/name;dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with dest.open('xb') as stream:stream.write(data)
        dest.chmod(0o600)
    if EMPLOYEES:subprocess.run(['/bin/bash',str(snapshot/'install-boss-employee.sh'),'prepare'],check=True)
    if SKILLS:
        configuration=pathlib.Path(tempfile.mkdtemp(prefix='devpilot-skills-config-',dir='/var/backups'))
        os.chmod(configuration,0o700)
        previous_sync=subprocess.run(['systemctl','is-active','--quiet','devpilot-skills-sync.service']).returncode==0
        for i,name in enumerate(config_paths):
            path=pathlib.Path(name)
            if path.is_symlink():raise ValueError('Unsafe skills service configuration')
            if path.exists():shutil.copy2(path,configuration/str(i))
        subprocess.run(['/bin/bash',str(snapshot/'install-skills.sh'),'prepare'],check=True)
    if sys.argv[1:]==['--prepare-skills-only']:raise SystemExit(0)
    subprocess.run(['/bin/bash',str(snapshot/'upgrade-workspace.sh')],env=dict(os.environ,DEVPILOT_ENABLE_SKILL_PUBLISH='1' if SKILLS else '0'),check=True)
    if EMPLOYEES:subprocess.run(['/bin/bash',str(snapshot/'install-boss-employee.sh'),'enable'],check=True)
except Exception:
    if configuration is not None:
        for i,name in enumerate(config_paths):
            path=pathlib.Path(name);saved=configuration/str(i)
            if saved.exists():shutil.copy2(saved,path)
            elif path.is_file() and not path.is_symlink():path.unlink()
        subprocess.run(['systemctl','daemon-reload'])
        subprocess.run(['systemctl','restart' if previous_sync else 'stop','devpilot-skills-sync.service'])
    raise
finally:shutil.rmtree(snapshot)
""".replace("MANIFEST", repr(manifest))
        .replace("EMPLOYEES", repr(employees))
        .replace("SKILLS", repr(skills))
    )
    (OUT / "upgrade-verified.py").write_bytes(loader.encode("utf-8"))
    digest = hashlib.sha256(loader.encode()).hexdigest()
    command = """sudo bash -c 'set -e; d=$(mktemp -d /var/tmp/devpilot-loader.XXXXXX); trap "rm -f $d/run.py; rmdir $d" EXIT; install -m 600 /opt/devpilot/workspace-release/upgrade-verified.py "$d/run.py"; echo "DIGEST  $d/run.py" | sha256sum -c -; python3 "$d/run.py"' """.replace(
        "DIGEST", digest
    ).strip()
    (OUT / "root-command.txt").write_text(command, encoding="utf-8")
    if skills:
        (OUT / "prepare-skills-command.txt").write_text(
            command.replace('python3 "$d/run.py"', 'python3 "$d/run.py" --prepare-skills-only'),
            encoding="utf-8",
        )
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Release prepared: {len(files)} explicit files; launcher SHA256 {digest}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--employees", action="store_true")
    parser.add_argument("--skills", action="store_true")
    args = parser.parse_args()
    build(args.employees, args.skills)

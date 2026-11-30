"""从已有 result.json 生成与原始清单绑定的逐题详情；不采集当前版本、不执行评测。"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from devpilot.evaluation import company_of, export_cases, validate_cases


def prepare(run_dir, out_dir, original_manifest=None):
    raw = Path(original_manifest or run_dir / "清单.json").read_bytes()
    manifest = json.loads(raw.decode("utf-8-sig"))
    company = company_of(manifest)
    if not company:
        raise ValueError("原始清单没有明确公司，不能补充")
    data = export_cases(
        json.loads((run_dir / "result.json").read_text(encoding="utf-8-sig")), run_dir.name, company
    )
    data["source_manifest_sha256"] = hashlib.sha256(raw).hexdigest()
    validate_cases(data, run_dir.name, company)
    out_dir.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    (out_dir / "cases.json").write_bytes(content)
    (out_dir / "payload_sha256.json").write_text(
        json.dumps({"files": {"cases.json": hashlib.sha256(content).hexdigest()}}), encoding="utf-8"
    )
    return len(data["cases"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--original-manifest", type=Path, help="从服务器下载的原清单；不改变其内容")
    args = ap.parse_args()
    print("已生成逐题详情：", prepare(args.run_dir, args.out_dir, args.original_manifest))

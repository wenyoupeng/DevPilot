"""Bounded, read-only evaluation archives and a shared export contract (stdlib only)."""

import hashlib
import json
import math
import os
import re
import stat
import threading
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from devpilot.config import data_path

RUN_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
MAX_FILE = 5 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
MAX_CASES = 2000
ALLOWED = {
    "manifest.json",
    "summary.md",
    "cases.json",
    "result.json",
    "report.html",
    "payload_sha256.json",
}


def commit_folder(source, destination):
    """Atomic no-replace commit, including races with non-cooperating writers."""
    if os.name == "nt":
        os.rename(source, destination)  # Windows rename never replaces a destination.
        return
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def clean(value, limit=4000):
    """Export text, never configuration objects or transport headers."""
    text = "" if value is None else str(value)
    for name in ("DEVPILOT_MCP_AUTH", "WEN_KB_MCP_AUTH", "OPENAI_API_KEY", "DEVIN_API_KEY"):
        secret = os.environ.get(name)
        if secret:
            text = text.replace(secret, "[凭据已隐藏]")
    text = re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----",
        "[私钥已隐藏]",
        text,
    )
    text = re.sub(r"(?i)\b(?:Basic|Bearer)\s+[A-Za-z0-9+/_.=\-]+", "[授权信息已隐藏]", text)
    text = re.sub(
        r'(?i)((?:password|passwd|token|api[_-]?key|secret|密码)["\']?\s*[=:：]\s*["\']?)[^\s,;"\']+',
        r"\1[已隐藏]",
        text,
    )
    text = re.sub(r"(?i)\bsk-[A-Za-z0-9_-]{12,}", "[密钥已隐藏]", text)
    text = re.sub(r'(?i)(?<![a-z0-9])[a-z]:[\\/](?!/)[^\s"<>|]+', "[本机路径已隐藏]", text)
    text = re.sub(r"(https?://)[^\s/@]+:[^\s/@]+@", r"\1[凭据已隐藏]@", text)
    text = re.sub(r'/(?:Users|home)/[^\s"<>|]+', "[本机路径已隐藏]", text)
    return text if len(text) <= limit else text[:limit] + "\n[内容已截断]"


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def references(rows):
    result = []
    for row in rows[:100] if isinstance(rows, list) else []:
        if isinstance(row, str):
            row = {"path": row}
        if not isinstance(row, dict):
            continue
        result.append(
            {
                k: (
                    number(row[k])
                    if k in {"start_line", "end_line", "line", "score"}
                    else clean(row[k], 1000)
                )
                for k in ("path", "title", "start_line", "end_line", "line", "score")
                if k in row
            }
        )
    return result


def export_cases(raw, run_id, company):
    data = raw.get("results") or {}
    results = data.get("results") or []
    if not isinstance(results, list) or len(results) > MAX_CASES:
        raise ValueError("评测题目数量超限或格式无效")
    cases, seen = [], set()
    for index, row in enumerate(results):
        tc, response = row.get("testCase") or {}, row.get("response") or {}
        variables, metadata = tc.get("vars") or {}, tc.get("metadata") or {}
        output = response.get("output") or {}
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except ValueError:
                output = {"markdown": output}
        if not isinstance(output, dict):
            output = {}
        ident = str(tc.get("id") or f"row-{index + 1}")
        # A repeated test id can represent multiple providers; retain every row.
        provider = str((row.get("provider") or {}).get("id") or "")
        case_key = hashlib.sha256((ident + "\0" + provider).encode()).hexdigest()[:24]
        if case_key in seen:
            case_key += "-" + str(index + 1)
        seen.add(case_key)
        assertions = []
        for assertion in (row.get("gradingResult") or {}).get("componentResults") or []:
            spec = assertion.get("assertion") or {}
            assertions.append(
                {
                    "name": clean(spec.get("metric") or spec.get("type") or "未命名", 120),
                    "passed": assertion.get("pass") is True,
                    "score": number(assertion.get("score")),
                    "reason": clean(assertion.get("reason"), 2000),
                }
            )
        error = response.get("error") or output.get("error") or (row.get("error"))
        if output.get("isError") and not error:
            error = "任务执行失败：" + str(output.get("status", "unknown"))
        error = clean(error, 2000)
        confidence = output.get("confidence")
        if isinstance(confidence, dict):
            confidence = "；".join(str(confidence.get(k) or "") for k in ("label", "meaning"))
        kind = (
            ("timeout" if re.search(r"timeout|timed out|超时", error, re.I) else "request_error")
            if error
            else ("passed" if row.get("success") is True else "assertion_failed")
        )
        payload = output.get("structured") or output.get("result") or {}
        if not isinstance(payload, dict):
            payload = {}
        hits = (
            output.get("matches")
            or output.get("results")
            or payload.get("matches")
            or payload.get("results")
            or []
        )
        cases.append(
            {
                "case_id": case_key,
                "test_id": clean(ident, 200),
                "provider": clean(provider, 300),
                "description": clean(tc.get("description"), 500),
                "question": clean(
                    variables.get("question")
                    or variables.get("query")
                    or row.get("prompt", {}).get("raw"),
                    8000,
                ),
                "tool": clean(variables.get("tool") or output.get("tool"), 120),
                "expected_checkpoints": [
                    clean(x, 500) for x in metadata.get("checkpoints", [])[:100]
                ]
                if isinstance(metadata.get("checkpoints"), list)
                else [],
                "expected_sources": references(
                    metadata.get("expected_sources")
                    or ([variables["expected_path"]] if variables.get("expected_path") else [])
                ),
                "passed": row.get("success") is True,
                "score": number(row.get("score")),
                "outcome": kind,
                "error": error,
                "latency_ms": number(output.get("latency_ms", row.get("latencyMs"))),
                "retries": number(output.get("retries")),
                "answer": clean(output.get("markdown"), 32000),
                "model": clean(output.get("model"), 200),
                "runtime_provider": clean(output.get("provider"), 100),
                "config_revision": clean(output.get("config_revision"), 100),
                "confidence": clean(confidence, 300),
                "evidence_status": clean(output.get("evidence_status"), 300),
                "citations": references(output.get("citations")),
                "sources": references(output.get("sources")),
                "hits": references(hits),
                "assertions": assertions,
            }
        )
    return {"schema_version": 2, "run_id": run_id, "knowledge_path": company, "cases": cases}


def aggregate(cases):
    metrics = {"total": len(cases), "passed": sum(c["passed"] for c in cases)}
    metrics["failed"] = metrics["total"] - metrics["passed"]
    metrics["pass_rate"] = metrics["passed"] / len(cases) if cases else None
    latencies = sorted(c["latency_ms"] for c in cases if number(c.get("latency_ms")) is not None)
    for p in (50, 95):
        metrics[f"latency_p{p}_ms"] = (
            latencies[round((len(latencies) - 1) * p / 100)] if latencies else None
        )
    named = {}
    for case in cases:
        for a in case["assertions"]:
            named.setdefault(a["name"], []).append(a)
    metrics["assertions"] = {
        name: {
            "total": len(items),
            "passed": sum(a["passed"] for a in items),
            "score": sum(scores) / len(scores)
            if (scores := [a["score"] for a in items if a["score"] is not None])
            else None,
        }
        for name, items in named.items()
    }
    for metric in ("hit_at_1", "hit_at_3"):
        items = named.get(metric, [])
        metrics[metric] = sum(a["passed"] for a in items) / len(items) if items else None
        metrics[metric + "_total"] = len(items)
    metrics["failed_ids"] = [c["test_id"] for c in cases if not c["passed"]]
    return metrics


def _validate_case_shape(c):
    if set(c) - {"runtime_provider", "config_revision"} != {
        "case_id",
        "test_id",
        "provider",
        "description",
        "question",
        "tool",
        "expected_checkpoints",
        "expected_sources",
        "passed",
        "score",
        "outcome",
        "error",
        "latency_ms",
        "retries",
        "answer",
        "model",
        "confidence",
        "evidence_status",
        "citations",
        "sources",
        "hits",
        "assertions",
    }:
        raise ValueError("逐题结果缺少必要字段或含非白名单字段")
    if type(c.get("passed")) is not bool or c.get("outcome") not in {
        "passed",
        "assertion_failed",
        "request_error",
        "timeout",
    }:
        raise ValueError("题目结果无效")


def _validate_case_scalars(c):
    for key in ("score", "latency_ms", "retries"):
        if c.get(key) is not None and number(c[key]) is None:
            raise ValueError("题目数值无效")
    for key, limit in {
        "test_id": 232,
        "question": 8100,
        "description": 532,
        "answer": 32100,
        "error": 2100,
        "model": 232,
        "provider": 332,
        "tool": 152,
        "confidence": 400,
        "evidence_status": 400,
        "runtime_provider": 132,
        "config_revision": 132,
    }.items():
        if key in c and (not isinstance(c[key], str) or len(c[key]) > limit):
            raise ValueError("题目文本格式或长度无效")


def _validate_case_assertions(c):
    if not isinstance(c.get("assertions"), list) or len(c["assertions"]) > 100:
        raise ValueError("断言无效")
    for a in c["assertions"]:
        if (
            not isinstance(a, dict)
            or not isinstance(a.get("name"), str)
            or type(a.get("passed")) is not bool
            or (a.get("score") is not None and number(a["score"]) is None)
        ):
            raise ValueError("断言评分无效")
        if len(a["name"]) > 200 or not isinstance(a.get("reason"), str) or len(a["reason"]) > 2100:
            raise ValueError("断言说明无效")


def _validate_case_refs(c):
    for key in ("citations", "sources", "hits", "expected_sources"):
        refs = c.get(key)
        if not isinstance(refs, list) or len(refs) > 100:
            raise ValueError("来源列表无效")
        for ref in refs:
            if not isinstance(ref, dict) or set(ref) - {
                "path",
                "title",
                "start_line",
                "end_line",
                "line",
                "score",
            }:
                raise ValueError("来源字段无效")
            for k, v in ref.items():
                if k in {"start_line", "end_line", "line", "score"}:
                    if v is not None and number(v) is None:
                        raise ValueError("来源行号无效")
                elif not isinstance(v, str) or len(v) > 1100:
                    raise ValueError("来源路径无效")


def _validate_case_checkpoints(c):
    if (
        not isinstance(c.get("expected_checkpoints"), list)
        or len(c["expected_checkpoints"]) > 100
        or any(not isinstance(x, str) or len(x) > 600 for x in c["expected_checkpoints"])
    ):
        raise ValueError("检查点无效")


def validate_cases(data, run_id, company):
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != 2
        or data.get("run_id") != run_id
        or data.get("knowledge_path") != company
    ):
        raise ValueError("逐题结果版本、运行编号或公司不匹配")
    cases = data.get("cases")
    if not isinstance(cases, list) or len(cases) > MAX_CASES:
        raise ValueError("逐题结果无效")
    seen = set()
    for c in cases:
        if (
            not isinstance(c, dict)
            or not re.fullmatch(r"[a-f0-9]{24}(?:-[0-9]+)?", str(c.get("case_id", "")))
            or c["case_id"] in seen
        ):
            raise ValueError("题目编号无效或重复")
        seen.add(c["case_id"])
        _validate_case_shape(c)
        _validate_case_scalars(c)
        _validate_case_assertions(c)
        _validate_case_refs(c)
        _validate_case_checkpoints(c)
    return data


def company_of(manifest):
    if not isinstance(manifest, dict):
        return None
    value = manifest.get("knowledge_path")
    if not value:
        kb = manifest.get("knowledge_base") or {}
        index = kb.get("server_index") if isinstance(kb, dict) else None
        value = index.get("knowledge_path") if isinstance(index, dict) else None
    return value if isinstance(value, str) and value and len(value) <= 120 else None


def read_regular(path, max_size=MAX_FILE):
    """Refuse symlinks, non-files and large payloads; open without following final links."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > max_size:
        raise ValueError("归档文件类型或体积无效")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        opened = os.fstat(f.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_ino != info.st_ino:
            raise ValueError("归档文件发生变化")
        raw = f.read(max_size + 1)
    if len(raw) > max_size:
        raise ValueError("归档文件过大")
    return raw


def verified_bundle(folder, supplemental=False):
    if folder.is_symlink() or not folder.is_dir() or folder.resolve() != folder.absolute():
        raise ValueError("归档目录无效")
    required = (
        {"cases.json", "payload_sha256.json"}
        if supplemental
        else {"manifest.json", "summary.md", "payload_sha256.json"}
    )
    names = set()
    for p in folder.iterdir():
        names.add(p.name)
        if len(names) > len(ALLOWED):
            raise ValueError("归档文件数量超限")
    if not required <= names or not names <= ALLOWED or (supplemental and names != required):
        raise ValueError("归档文件清单无效")
    raw = {name: read_regular(folder / name) for name in names}
    if sum(map(len, raw.values())) > MAX_TOTAL:
        raise ValueError("归档总体积超限")
    declared = parse_json(raw["payload_sha256.json"])
    hashes = {
        name: hashlib.sha256(blob).hexdigest()
        for name, blob in raw.items()
        if name != "payload_sha256.json"
    }
    if not isinstance(declared, dict) or declared.get("files") != hashes:
        raise ValueError("归档完整性校验失败")
    return raw


def parse_json(raw):
    try:
        return json.loads(
            raw.decode("utf-8-sig"),
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("非有限数值")),
        )
    except (RecursionError, UnicodeError) as exc:
        raise ValueError("归档JSON无效") from exc


def _validate_metrics(metrics):
    if not isinstance(metrics, dict) or any(
        type(metrics.get(k)) is not int or metrics[k] < 0 for k in ("total", "passed", "failed")
    ):
        raise ValueError("归档指标无效")
    if metrics["total"] > MAX_CASES or metrics["passed"] + metrics["failed"] != metrics["total"]:
        raise ValueError("归档指标数量不一致")
    for key in ("pass_rate", "hit_at_1", "hit_at_3", "latency_p50_ms", "latency_p95_ms"):
        if metrics.get(key) is not None and number(metrics[key]) is None:
            raise ValueError("归档指标数值无效")
        if (
            key in {"pass_rate", "hit_at_1", "hit_at_3"}
            and metrics.get(key) is not None
            and not 0 <= metrics[key] <= 1
        ):
            raise ValueError("归档比率无效")


def validate_manifest(manifest, run_id):
    if not isinstance(manifest, dict) or manifest.get("run_id") != run_id:
        raise ValueError("归档清单无效")
    if manifest.get("schema_version", 1) not in (1, 2):
        raise ValueError("不支持的归档版本")
    if not isinstance(manifest.get("knowledge_base", {}), dict):
        raise ValueError("知识库版本信息无效")
    kb = manifest.get("knowledge_base", {})
    if kb.get("head") is not None and not isinstance(kb["head"], str):
        raise ValueError("知识库提交编号无效")
    if kb.get("dirty") is not None and type(kb["dirty"]) is not bool:
        raise ValueError("知识库工作区状态无效")
    for key in (
        "test_set",
        "eval_rules_sha256",
        "mcp_service_version",
        "promptfoo_version",
        "node_version",
    ):
        if manifest.get(key) is not None and (
            not isinstance(manifest[key], str) or len(manifest[key]) > 200
        ):
            raise ValueError("版本字段无效")
    for key in ("suite", "finished_at", "test_set_sha256"):
        if not isinstance(manifest.get(key), str) or len(manifest[key]) > 200:
            raise ValueError("归档版本信息无效")
    datetime.fromisoformat(manifest["finished_at"])
    _validate_metrics(manifest.get("metrics"))
    return manifest


def _row_matches(row, suite, start, end, outcome):
    if suite and row["suite"] != suite:
        return False
    date = str(row.get("finished_at") or "")[:10]
    if (start and date < start) or (end and date > end):
        return False
    failed = row["metrics"].get("failed", 0)
    return not ((outcome == "passed" and failed) or (outcome == "failed" and not failed))


class EvalStore:
    def __init__(self, root=None):
        self.root = Path(
            root or data_path("EVAL_ROOT", "/var/lib/devpilot/eval", "/var/lib/kb-eval")
        ).absolute()
        self.cache = OrderedDict()
        self.lock = threading.RLock()

    def _folder(self, category, run_id):
        if not RUN_ID.fullmatch(run_id):
            raise ValueError("运行编号无效")
        folder = self.root / category / run_id
        if folder.resolve() != folder.absolute():
            raise ValueError("归档路径无效")
        return folder

    def _load(self, run_id, company):
        folder = self._folder("runs", run_id)
        raw = verified_bundle(folder)
        manifest = validate_manifest(parse_json(raw["manifest.json"]), run_id)
        if manifest.get("run_id") != run_id or company_of(manifest) != company:
            raise FileNotFoundError("未找到当前公司评测")
        data = None
        detail_error = False
        if "cases.json" in raw:
            data = validate_cases(parse_json(raw["cases.json"]), run_id, company)
        else:
            supplement = self._folder("details", run_id)
            if supplement.exists() or supplement.is_symlink():
                try:
                    extra = verified_bundle(supplement, True)
                    data = validate_cases(parse_json(extra["cases.json"]), run_id, company)
                    if (
                        data.get("source_manifest_sha256")
                        != hashlib.sha256(raw["manifest.json"]).hexdigest()
                    ):
                        raise ValueError("补充详情与原归档不匹配")
                except (OSError, ValueError, TypeError, KeyError):
                    data, detail_error = None, True
        # No raw config, vault paths, transport headers or original HTML in API responses.
        keys = (
            "run_id",
            "suite",
            "finished_at",
            "test_set",
            "test_set_sha256",
            "eval_rules_sha256",
            "mcp_service_version",
            "promptfoo_version",
            "node_version",
            "schema_version",
            "engine_config",
        )
        result = {k: manifest.get(k) for k in keys}
        result["knowledge_path"] = company
        kb = manifest.get("knowledge_base") or {}
        result["knowledge_base"] = {
            k: kb.get(k) for k in ("head", "dirty", "server_index_observed_at")
        }
        result["metrics"] = (
            aggregate(data["cases"])
            if data is not None
            else {
                k: manifest["metrics"].get(k)
                for k in (
                    "total",
                    "passed",
                    "failed",
                    "pass_rate",
                    "hit_at_1",
                    "hit_at_3",
                    "latency_p50_ms",
                    "latency_p95_ms",
                )
            }
        )
        result["details_available"] = data is not None
        result["details_error"] = detail_error
        result["archived_at"] = folder.stat().st_mtime
        result["models"] = (
            sorted({c.get("model") for c in data["cases"] if c.get("model")}) if data else []
        )
        result["summary"] = clean(raw["summary.md"].decode("utf-8-sig"), 60000)
        result["cases"] = data["cases"] if data else []
        return result

    def get(self, run_id, company):
        with self.lock:
            return self._cached_get(run_id, company)

    def _cached_get(self, run_id, company):
        # Signature covers every allowed payload; cache never bypasses permission checks.
        folder = self._folder("runs", run_id)
        extra = self._folder("details", run_id)
        signature = []
        for directory in (folder, extra):
            if directory.is_symlink():
                raise ValueError("归档目录不能是链接")
            if directory.exists():
                entries = []
                for entry in directory.iterdir():
                    entries.append(entry)
                    if len(entries) > len(ALLOWED):
                        raise ValueError("归档文件数量超限")
                for path in sorted(entries):
                    info = path.lstat()
                    signature.append(
                        (
                            str(path),
                            info.st_ino,
                            info.st_size,
                            info.st_mtime_ns,
                            info.st_ctime_ns,
                            info.st_mode,
                        )
                    )
        key = (company, run_id, tuple(signature))
        if key not in self.cache:
            self.cache[key] = self._load(run_id, company)
            while len(self.cache) > 16:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]

    @staticmethod
    def overview(row):
        return {k: v for k, v in row.items() if k not in {"cases", "summary"}}

    def listing(self, company, query):
        page, size = pagination(query)
        suite, outcome = query.get("suite", ""), query.get("outcome", "")
        start, end = query.get("start", ""), query.get("end", "")
        for value in (start, end):
            if value:
                datetime.strptime(value, "%Y-%m-%d")
        runs = self.root / "runs"
        if runs.resolve() != runs.absolute():
            raise ValueError("评测目录无效")
        result, invalid = [], 0
        if runs.exists():
            # Bounded scan and bounded cache suit the small single-server deployment.
            for i, folder in enumerate(runs.iterdir()):
                if i >= 2000:
                    raise ValueError("归档超过2000份，请先分期归档")
                if not RUN_ID.fullmatch(folder.name):
                    continue
                try:
                    row = self.get(folder.name, company)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError, TypeError, KeyError):
                    invalid += 1
                    continue
                if not _row_matches(row, suite, start, end, outcome):
                    continue
                result.append(self.overview(row))
        result.sort(key=lambda row: str(row.get("finished_at") or ""), reverse=True)
        return {
            "runs": result[(page - 1) * size : page * size],
            "total": len(result),
            "page": page,
            "page_size": size,
            "invalid_archives": invalid,
            "trend": [
                {
                    k: r[k]
                    for k in (
                        "run_id",
                        "suite",
                        "finished_at",
                        "test_set_sha256",
                        "eval_rules_sha256",
                        "metrics",
                    )
                }
                for r in result[:100][::-1]
            ],
        }

    def compare(self, left, right, company):
        a, b = self.get(left, company), self.get(right, company)
        if a["suite"] != b["suite"]:
            raise ValueError("只能比较同类评测")
        hashes = ("test_set_sha256", "eval_rules_sha256")
        comparable = all(
            isinstance(a[k], str) and re.fullmatch("[a-f0-9]{64}", a[k]) and a[k] == b[k]
            for k in hashes
        )
        ac, bc = ({c["case_id"]: c for c in r["cases"]} for r in (a, b))
        changes = []
        for ident in sorted(ac.keys() | bc.keys()):
            x, y = ac.get(ident), bc.get(ident)
            change = (
                "added"
                if x is None
                else "removed"
                if y is None
                else "regression"
                if x["passed"] and not y["passed"]
                else "recovered"
                if not x["passed"] and y["passed"]
                else "unchanged"
            )
            changes.append(
                {
                    "case_id": ident,
                    "test_id": (x or y)["test_id"],
                    "question": (y or x).get("question"),
                    "change": change,
                    "before": x
                    and {"passed": x["passed"], "score": x["score"], "latency_ms": x["latency_ms"]},
                    "after": y
                    and {"passed": y["passed"], "score": y["score"], "latency_ms": y["latency_ms"]},
                }
            )
        deltas = {}
        if comparable:
            for metric in ("pass_rate", "hit_at_1", "hit_at_3", "latency_p50_ms", "latency_p95_ms"):
                x, y = a["metrics"].get(metric), b["metrics"].get(metric)
                deltas[metric] = y - x if number(x) is not None and number(y) is not None else None
        return {
            "before": self.overview(a),
            "after": self.overview(b),
            "comparable": bool(comparable),
            "deltas": deltas,
            "changes": changes,
            "notice": "同测试集与规则，可对比指标变化；仍需核对模型和知识库版本。"
            if comparable
            else "测试集或规则不同：仅共同题目可辅助比较，不代表整体提升或退化。",
        }


def pagination(query):
    page, size = int(query.get("page", 1)), int(query.get("page_size", 25))
    if not 1 <= page <= 10000 or not 1 <= size <= 100:
        raise ValueError("分页参数无效")
    return page, size

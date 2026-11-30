"""Bounded, deterministic recruitment analysis; never invents job responsibilities."""

import collections
import datetime as dt
import hashlib
import re


def identity(row):
    return hashlib.sha256(
        "\0".join(
            str(row.get(k, "")).strip().casefold() for k in ("jobName", "brandName", "salaryDesc")
        ).encode()
    ).hexdigest()[:24]


def salary(value):
    """Monthly CNY thousands only. Daily/hourly/yearly offers remain unclassified."""
    if any(x in value for x in ("/天", "/时", "/年", "每天", "年薪")):
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*[kK千]", value)
    if match:
        return float(match[1]), float(match[2])
    match = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*元/月", value)
    if match:
        return float(match[1]) / 1000, float(match[2]) / 1000
    return None


def matches(row, params):
    degree = params["degree"]
    if degree == "大专及以下":
        if not re.search(r"不限|大专|中专|高中|初中", row.get("jobDegree", "")):
            return False
    elif degree != "不限" and row.get("jobDegree", "") != degree:
        return False
    if params["experience"] != "不限" and row.get("jobExperience", "") != params["experience"]:
        return False
    if params["salary_min"] or params["salary_max"]:
        bounds = salary(row.get("salaryDesc", ""))
        if not bounds:
            return False
        if params["salary_min"] and bounds[0] < params["salary_min"]:
            return False
        if params["salary_max"] and bounds[0] > params["salary_max"]:
            return False
    return True


def clean_row(row, detail, rank):
    fields = (
        "jobName",
        "salaryDesc",
        "brandName",
        "cityName",
        "areaDistrict",
        "jobExperience",
        "jobDegree",
        "brandIndustry",
    )
    out = {k: str(row.get(k, "")).strip()[:300] for k in fields}
    out.update(
        rank=rank,
        industry=out.pop("brandIndustry"),
        postDescription=str(detail)[:30000],
        description_truncated=len(str(detail)) > 30000,
    )
    skills = row.get("skills", [])
    out["skills"] = [str(s)[:80] for s in skills[:30]] if isinstance(skills, list) else []
    out["case_id"] = identity(out)
    # Search credentials, recruiter identities and cookies are deliberately not persisted.
    return out


def escape(value):
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("|", "\\|")
        .replace("\n", " ")
    )


def build(rows, params, previous=None, complete=True):
    old = {identity(r) for r in previous} if previous is not None else None
    new = [r for r in rows if old is not None and identity(r) not in old]
    lines = [
        "# BOSS直聘职位分析",
        "",
        f"关键词：{escape(params['keyword'])}；城市代码：{params['city']}；详情：{len(rows)}/{params['limit']}。",
        "",
        "数据为采集时的职位描述，仅供个人求职分析；摘要为原文摘录，不代表岗位真实性核验。",
        "采集完整。" if complete else "采集未完成，以下仅为已取得的部分数据。",
        "",
    ]
    if old is None:
        lines += ["昨日无同条件成功记录，不把全部职位误报为新增。", ""]
    else:
        lines += [f"## 新增职位（{len(new)}）", ""]
        lines += [
            f"- {escape(r['jobName'])} / {escape(r['brandName'])} / {escape(r['salaryDesc'])}"
            for r in new
        ]
        lines += ["", "新增仅表示相对昨日采集样本新增；排序变化或采集数量不同也可能影响结果。", ""]
    lines += ["## 职位列表", "", "| 职位 | 公司 | 薪资 | 学历 | 经验 |", "|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            "| "
            + " | ".join(
                escape(r.get(k, ""))
                for k in ("jobName", "brandName", "salaryDesc", "jobDegree", "jobExperience")
            )
            + " |"
        )
    lines += ["", "## 岗位职责摘录", ""]
    for r in rows:
        lines += [f"### {r['rank']}. {escape(r['jobName'])} / {escape(r['brandName'])}", ""]
        parts = [s.strip() for s in re.split(r"[\n。；]+", r["postDescription"]) if s.strip()]
        lines += ["- " + escape(s[:240]) for s in parts[:5]] or ["- 未获取有效职责原文。"]
        if len(parts) < 3:
            lines += ["- 原文不足三条，不补写不存在的职责。"]
        lines += [""]
    degrees = collections.Counter(r["jobDegree"] or "未说明" for r in rows)
    wages = collections.Counter(r["salaryDesc"] or "未说明" for r in rows)
    skills = collections.Counter(s.casefold() for r in rows for s in set(r.get("skills", [])))
    directions = collections.Counter()
    taxonomy = {
        "AI / Agent": r"agent|人工智能|大模型|llm",
        "后端开发": r"后端|\.net|java|python|golang",
        "前端开发": r"前端|vue|react",
        "测试 / 运维": r"测试|运维|sre",
    }
    for r in rows:
        found = [
            label for label, pattern in taxonomy.items() if re.search(pattern, r["jobName"], re.I)
        ]
        directions.update(found or ["其他 / 未分类"])
    lines += ["## 方向与分布", "", "方向分类按职位名称关键词粗分，可同时属于多类，不作为职业建议。"]
    for label, counter in [
        ("方向", directions),
        ("薪资原文", wages),
        ("学历门槛", degrees),
        ("高频技能", skills),
    ]:
        lines += ["", f"### {label}", ""] + [
            "- " + escape(k) + f"：{v}" for k, v in counter.most_common(20)
        ]
        if not counter:
            lines += ["- 未记录。"]
    return {
        "schema_version": 1,
        "collected_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(),
        "parameters": params,
        "complete": complete,
        "count": len(rows),
        "jobs": rows,
        "daily_diff": {
            "baseline_available": old is not None,
            "new_ids": [identity(r) for r in new],
        },
        "report": "\n".join(lines) + "\n",
    }

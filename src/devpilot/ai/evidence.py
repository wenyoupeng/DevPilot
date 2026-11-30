"""Evidence completeness labels; never a probability of answer correctness."""

import logging

# 离线 25 题的 retrieval/rerank top-1：不能答 0.19/0.24/0.31/0.52/0.57，能答中位数 0.76、最低 0.28。
# 取 0.60，略高于不能答最高分，避免模型误标「能答」时给出高置信；能答且检索够稳才进 high。
HIGH_RETRIEVAL_SCORE = 0.60

# L4 端到端里，模型把 5 道不能答题都标成了「部分能答」。
# 不能答 top-1：0.19/0.24/0.31/0.52/0.57；真正的部分能答最低 0.42，
# 能答被标成部分能答的最低 0.39。0.52/0.57 与部分能答（0.42/0.56）重叠，
# 若取 0.57 会误拒 QA-017（能答 0.39）、QA-021（部分 0.42）、QA-025（部分 0.56）。
# 取 0.35，卡在不能答第三高 0.31 与能答误标最低 0.39 的间隙：
# 兜住低分不能答（含 L4 漏拒的 QA-027），避免误伤能答/部分能答。
PARTIAL_UNANSWERABLE_SCORE = 0.35

# 上面两个阈值都是在「混合检索 + rerank 精排」的分数上标定的（精排分 0~1）。
# 关掉 rerank 时 top-1 是 RRF 融合分（约 0.03~0.05），量纲完全不同：
# 拿 0.60 去比，永远给不出高置信；拿 0.35 去比，每个「部分能答」都会被兜底成不能答。
# 所以只有分数量纲是 rerank 时才用阈值；其他量纲只看模型的可答性标签。
CALIBRATED_SCORE_KIND = "rerank"


def _comparable_score(top1_score, score_kind):
    """只返回能和阈值比较的分数；量纲不是精排分时返回 None。"""
    if score_kind != CALIBRATED_SCORE_KIND:
        return None
    return top1_score if isinstance(top1_score, (int, float)) else None


def apply_partial_unanswerable_backstop(answerability, top1_score, job_id="", score_kind=None):
    score = _comparable_score(top1_score, score_kind)
    if answerability == "部分能答" and score is not None and score < PARTIAL_UNANSWERABLE_SCORE:
        # 只记录任务号和检索分，不写问句、原文、密钥或证据正文。
        logging.getLogger(__name__).warning(
            "partial_unanswerable_backstop job=%s top1=%s", job_id, score
        )
        return "不能答"
    return answerability


def confidence(
    sources,
    citations,
    missing,
    bounded,
    user_records=False,
    answerability=None,
    top1_score=None,
    job_id="",
    query="",
    top1_score_kind=None,
):
    reasons = []
    conflict = False
    if citations:
        reasons.append(f"已校验 {len(citations)} 处来源及行号；引用存在不等于结论正确")
    else:
        reasons.append("没有有效的知识库原文引用")
    if bounded or any(s.get("truncated") for s in sources):
        reasons.append("目录或原文存在截断，覆盖不完整")
    if missing:
        reasons.append("仍有待补充信息")
    if user_records:
        reasons.append("包含用户提供的工作记录，未经独立核实")
    # 未传入 answerability 时沿用旧规则：有引用为中，无引用为低（日报周报等）。
    original = answerability
    answerability = apply_partial_unanswerable_backstop(
        answerability, top1_score, job_id, top1_score_kind
    )
    # 量纲不是精排分时 score 为 None：不比阈值，不兜底，也不记冲突日志。
    score = _comparable_score(top1_score, top1_score_kind)
    if answerability == "不能答":
        level = "low"
        if original == "部分能答" and score is not None:
            reasons.insert(
                0,
                f"模型标为部分能答，但检索第一名分数 {score:.2f} 低于不能答兜底阈值，按不能答处理",
            )
        else:
            reasons.insert(0, "模型判定证据不能直接回答")
    elif answerability == "部分能答":
        level = "medium"
        reasons.insert(0, "模型判定只能部分回答")
    elif answerability == "能答":
        if score is not None and score >= HIGH_RETRIEVAL_SCORE:
            level = "high"
            reasons.insert(0, f"模型判定能答，且检索第一名分数 {score:.2f} 达到阈值")
        elif score is None and top1_score_kind != CALIBRATED_SCORE_KIND:
            # 没有可比的精排分：只有一个信号，没法交叉验证，所以最多给中，也不算冲突。
            level = "medium"
            reasons.insert(
                0, "模型判定能答；当前检索未启用精排，没有可比的分数做交叉验证，不给高置信"
            )
        else:
            level = "medium"
            shown = "无" if score is None else f"{score:.2f}"
            reasons.insert(0, f"模型判定能答，但检索第一名分数 {shown} 低于阈值，不给高置信")
            # 只记录题号、问句、分数和已校验引用路径，不写原文、密钥或证据正文。
            refs = [
                f"{c.get('path', '')}:{c.get('start_line')}-{c.get('end_line')}" for c in citations
            ]
            conflict = True
            logging.getLogger(__name__).warning(
                "answerability_conflict job=%s query=%s top1=%s citations=%s",
                job_id,
                query,
                score,
                refs,
            )
    else:
        # High is deliberately not inferred from citation count alone.
        level = "medium" if citations else "low"
    return {
        "level": level,
        "label": {"high": "高", "medium": "中", "low": "低"}[level],
        "reasons": reasons,
        "meaning": "证据充分程度，不代表答案正确概率",
        "human_reviewed": False,
        "conflict": conflict,
    }

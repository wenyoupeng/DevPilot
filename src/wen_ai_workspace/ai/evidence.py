"""Evidence completeness labels; never a probability of answer correctness."""
import logging

# 离线 25 题的 retrieval/rerank top-1：不能答 0.19/0.24/0.31/0.52/0.57，能答中位数 0.76、最低 0.28。
# 取 0.60，略高于不能答最高分，避免模型误标「能答」时给出高置信；能答且检索够稳才进 high。
HIGH_RETRIEVAL_SCORE = 0.60


def confidence(sources, citations, missing, bounded, user_records=False,
               answerability=None, top1_score=None, job_id='', query=''):
    reasons = []
    conflict = False
    if citations:
        reasons.append(f'已校验 {len(citations)} 处来源及行号；引用存在不等于结论正确')
    else:
        reasons.append('没有有效的知识库原文引用')
    if bounded or any(s.get('truncated') for s in sources):
        reasons.append('目录或原文存在截断，覆盖不完整')
    if missing:
        reasons.append('仍有待补充信息')
    if user_records:
        reasons.append('包含用户提供的工作记录，未经独立核实')
    # 未传入 answerability 时沿用旧规则：有引用为中，无引用为低（日报周报等）。
    if answerability == '不能答':
        level = 'low'
        reasons.insert(0, '模型判定证据不能直接回答')
    elif answerability == '部分能答':
        level = 'medium'
        reasons.insert(0, '模型判定只能部分回答')
    elif answerability == '能答':
        score = top1_score if isinstance(top1_score, (int, float)) else None
        if score is not None and score >= HIGH_RETRIEVAL_SCORE:
            level = 'high'
            reasons.insert(0, f'模型判定能答，且检索第一名分数 {score:.2f} 达到阈值')
        else:
            level = 'medium'
            shown = '无' if score is None else f'{score:.2f}'
            reasons.insert(0, f'模型判定能答，但检索第一名分数 {shown} 低于阈值，不给高置信')
            # 只记录题号、问句、分数和已校验引用路径，不写原文、密钥或证据正文。
            refs = [f"{c.get('path', '')}:{c.get('start_line')}-{c.get('end_line')}" for c in citations]
            conflict = True
            logging.getLogger(__name__).warning(
                'answerability_conflict job=%s query=%s top1=%s citations=%s',
                job_id, query, score, refs)
    else:
        # High is deliberately not inferred from citation count alone.
        level = 'medium' if citations else 'low'
    return {'level': level, 'label': {'high': '高', 'medium': '中', 'low': '低'}[level],
            'reasons': reasons, 'meaning': '证据充分程度，不代表答案正确概率',
            'human_reviewed': False, 'conflict': conflict}

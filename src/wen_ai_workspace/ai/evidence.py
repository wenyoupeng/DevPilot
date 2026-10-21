"""Evidence completeness labels; never a probability of answer correctness."""


def confidence(sources, citations, missing, bounded, user_records=False):
    reasons = []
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
    # High is deliberately not inferred from citation count: semantic entailment is
    # not established by checking paths and ranges. Reserve it for reviewed evidence.
    level = 'medium' if citations else 'low'
    return {'level': level, 'label': {'medium': '中', 'low': '低'}[level],
            'reasons': reasons, 'meaning': '证据充分程度，不代表答案正确概率',
            'human_reviewed': False}

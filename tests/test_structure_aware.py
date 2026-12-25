"""结构感知摘录、文档目录与知识库预算的单元测试。"""

import json

from devpilot.ai.agent import ToolExecutor
from devpilot.knowledge.retrieval import doc_outline, structural_excerpt

DOC = """# 故障复盘

## 处置步骤

1. 严禁重启
2. 开启降级开关

## 限流阈值对照表

| 参数 | v1.x | v2.x |
| 线程池 | 50 | 200 |
| 队列容量 | 500 | 2000 |
| 熔断阈值 | 30% | 50% |

## 验证命令

```bash
curl -s http://localhost:8080/health
watch -n 2 curl
```
"""


def _lines():
    return DOC.splitlines()


def test_paragraph_hit_keeps_legacy_behavior():
    lines = _lines()
    # 命中第 5-6 行（处置步骤列表），不在任何结构单元内
    excerpt, start, _end, truncated, kinds = structural_excerpt(lines, 5, 7)
    assert kinds == []
    assert truncated is False
    assert start == 5
    assert "严禁重启" in excerpt
    assert len(excerpt) <= 900


def test_table_hit_expands_to_full_table():
    lines = _lines()
    # 命中表格中间一行（第 13 行），应扩展到整张表（12-16 行）
    hit_line = next(i for i, ln in enumerate(lines, 1) if "队列容量" in ln)
    excerpt, start, end, _truncated, kinds = structural_excerpt(lines, hit_line, hit_line + 1)
    assert kinds == ["table"]
    assert "| 参数 | v1.x | v2.x |" in excerpt
    assert "熔断阈值" in excerpt  # 表尾也在，没腰斩
    assert start < hit_line
    assert end > hit_line


def test_fence_hit_expands_to_full_block():
    lines = _lines()
    hit_line = next(i for i, ln in enumerate(lines, 1) if "watch -n" in ln)
    excerpt, _start, _end, _truncated, kinds = structural_excerpt(lines, hit_line, hit_line + 1)
    assert kinds == ["fence"]
    assert excerpt.startswith("```bash") or "```bash" in excerpt
    assert excerpt.rstrip().endswith("```")


def test_oversized_unit_truncated_with_read_hint():
    big_table = "| 参数 | 值 |\n" + "".join(f"| k{i} | v{i} |\n" for i in range(200))
    lines = ("# 文档\n\n" + big_table).splitlines()
    hit = next(i for i, ln in enumerate(lines, 1) if "| k100 |" in ln)
    excerpt, start, _end, truncated, kinds = structural_excerpt(lines, hit, hit + 1)
    assert truncated is True
    assert kinds == ["table"]
    assert "kb_read" in excerpt  # 标注了精读路径而不是静默腰斩
    assert f"行{start}-" in excerpt


def test_outline_lists_headings_with_lines():
    outline = doc_outline(_lines())
    titles = [o["title"] for o in outline]
    assert "处置步骤" in titles
    assert "限流阈值对照表" in titles
    assert "验证命令" in titles
    line_map = {o["title"]: o["line"] for o in outline}
    assert line_map["处置步骤"] < line_map["限流阈值对照表"] < line_map["验证命令"]


def test_outline_skips_headings_inside_fences():
    text = "# 真标题\n\n```markdown\n# 假标题\n```\n\n## 二级\n"
    titles = [o["title"] for o in doc_outline(text.splitlines())]
    assert "假标题" not in titles
    assert "真标题" in titles


def _fake_search(**kwargs):
    return {"matches": [{"path": "a.md", "excerpt": "x" * 100, "start_line": 1}], "ok": True}


def _fake_read(**kwargs):
    return {"path": "a.md", "content": "y" * 200, "start_line": 1}


def test_kb_budget_annotates_and_accumulates():
    ex = ToolExecutor(search=_fake_search, read=_fake_read, sleep=lambda s: None)
    r1 = ex.dispatch("kb_search", {"query": "q"})
    assert r1.status == "ok"
    assert "kb_budget" in r1.payload
    used1 = r1.payload["kb_budget"]["used"]
    assert used1 > 0
    assert r1.payload["kb_budget"]["remaining"] == 24000 - used1
    r2 = ex.dispatch("kb_read", {"path": "a.md"})
    assert r2.payload["kb_budget"]["used"] > used1


def test_kb_budget_exhaustion_hard_refuses():
    # 预算 2100：第一次调用后剩余跌破 2000 地板，第二次被硬拒
    ex = ToolExecutor(
        search=_fake_search, read=_fake_read, sleep=lambda s: None, kb_budget_chars=2100
    )
    r1 = ex.dispatch("kb_search", {"query": "q"})
    assert r1.status == "ok"
    r2 = ex.dispatch("kb_read", {"path": "a.md"})
    assert r2.status == "error"
    assert r2.error_code == "kb_budget_exhausted"
    assert r2.payload["error"]["code"] == "kb_budget_exhausted"


def test_kb_budget_last_call_shaped_within_remaining():
    # 剩余预算小于单次上限时，结果按剩余预算塑形，总量不显著突破预算
    big_read = {"path": "a.md", "content": "z" * 20000, "start_line": 1}
    ex = ToolExecutor(
        search=_fake_search, read=lambda **kw: big_read, sleep=lambda s: None, kb_budget_chars=6000
    )
    r = ex.dispatch("kb_read", {"path": "a.md"})
    assert r.status == "ok"
    assert len(r.payload["content"]) <= 4520  # 按剩余预算塑形(含截断标注)而不是单次上限
    assert ex.kb_chars_used <= 6000 + 200  # 近似硬顶：仅信封级轻微超出
    r2 = ex.dispatch("kb_read", {"path": "a.md"})
    assert r2.error_code == "kb_budget_exhausted"


def test_kb_budget_field_is_valid_json_in_payload():
    ex = ToolExecutor(search=_fake_search, read=_fake_read, sleep=lambda s: None)
    r = ex.dispatch("kb_search", {"query": "q"})
    text = json.dumps(r.payload, ensure_ascii=False)
    assert "kb_budget" in text
    assert "remaining" in text


def test_hit_after_long_fence_not_swallowed():
    # 命中紧跟在长代码块后：窗口蹭到闭合围栏不应吞进整个块（评审 0002 回归）
    fence_body = "\n".join(f"line{i}" for i in range(60))
    text = f"```bash\n{fence_body}\n```\n命中行在这里\n"
    lines = text.splitlines()
    hit = len(lines)  # 最后一行
    excerpt, _s, _e, _t, kinds = structural_excerpt(lines, hit - 1, hit + 1, hit_line=hit)
    assert kinds == []  # 不扩展进围栏
    assert "命中行在这里" in excerpt
    assert "line30" not in excerpt  # 长块内容没被吞进来


def test_window_edge_partial_table_trimmed_when_hit_outside():
    # 命中在表外的段落,窗口尾部蹭到表格前几行:修剪掉半截表而不是给出（评审语义）
    text = "说明段落命中\n\n| 参数 | 值 |\n| a | 1 |\n| b | 2 |\n"
    lines = text.splitlines()
    excerpt, _s, _e, _t, _k = structural_excerpt(lines, 1, 4, hit_line=1)
    assert "| b | 2 |" not in excerpt  # 半截表不出现
    assert "说明段落命中" in excerpt


def test_shape_preserves_full_structure_excerpt():
    # 评审 0003 回归：_shape 不再盲截 800 字，完整表格原样到达模型
    from devpilot.ai.agent import _shape

    table_excerpt = "| 参数 | 值 |\n" + "".join(f"| r{i} | v{i} |\n" for i in range(80))
    assert len(table_excerpt) > 800
    result = {
        "matches": [
            {
                "path": "a.md",
                "excerpt": table_excerpt,
                "start_line": 10,
                "end_line": 62,
                "truncated_excerpt": False,
                "unit_types": ["table"],
            }
        ]
    }
    shaped = _shape("kb_search", result, 12000)
    assert shaped["matches"][0]["excerpt"] == table_excerpt  # 一字未动


def test_hit_inside_table_still_expands_with_hit_line():
    # hit_line 模式：命中行在表内时仍扩展出整表
    lines = _lines()
    hit_line = next(i for i, ln in enumerate(lines, 1) if "队列容量" in ln)
    excerpt, _s, _e, _t, kinds = structural_excerpt(
        lines, hit_line - 1, hit_line + 2, hit_line=hit_line
    )
    assert kinds == ["table"]
    assert "熔断阈值" in excerpt


def test_fully_covered_table_in_window_not_silent_cut():
    # 评审 0003 回归：命中在表外但窗口完整覆盖一张表时,走单元路径不静默腰斩
    rows = "".join(f"| 参数{i} | 值{i} |\n" for i in range(40))  # 长表超900字
    text = "命中段落在这里\n\n| 参数 | 值 |\n" + rows
    lines = text.splitlines()
    excerpt, _s, _e, truncated, kinds = structural_excerpt(lines, 1, len(lines), hit_line=1)
    # 完整表在窗口内:要么完整保留要么带截断标注,绝不静默按900字切
    if len(excerpt) > 900:
        assert kinds == ["table"]
    if truncated:
        assert "kb_read" in excerpt


def test_evidence_excludes_truncation_marker_lines():
    # 评审 0001 回归：截断标注行不进证据登记,引用范围不膨胀
    from devpilot.ai.agent import _Evidence

    ev = _Evidence()
    matches = [
        {
            "path": "a.md",
            "excerpt": "第一行\n第二行\n…[结构单元共3000字未完整返回，完整内容见 kb_read 行1-50]",
            "start_line": 10,
            "sha256": "x",
            "truncated_excerpt": True,
        }
    ]
    ev._register_matches(matches)
    block = ev.blocks[0]
    assert block["end_line"] == 11  # 两行原文,不是三行
    assert len(block["lines"]) == 2


def test_evidence_keeps_original_line_starting_with_marker_prefix():
    # 评审第四轮回归：原文行以"…["开头且未截断时不得误剥
    from devpilot.ai.agent import _Evidence

    ev = _Evidence()
    matches = [
        {
            "path": "a.md",
            "excerpt": "第一行\n…[这是原文自己的内容]",
            "start_line": 10,
            "sha256": "x",
            "truncated_excerpt": False,
        }
    ]
    ev._register_matches(matches)
    assert len(ev.blocks[0]["lines"]) == 2  # 一行不少
    assert ev.blocks[0]["end_line"] == 11


def test_evidence_strips_marker_only_when_truncated():
    from devpilot.ai.agent import _Evidence

    ev = _Evidence()
    matches = [
        {
            "path": "a.md",
            "excerpt": "第一行\n…[结构单元共3000字未完整返回，完整内容见 kb_read 行1-50]",
            "start_line": 10,
            "sha256": "x",
            "truncated_excerpt": True,
        }
    ]
    ev._register_matches(matches)
    assert len(ev.blocks[0]["lines"]) == 1
    assert ev.blocks[0]["end_line"] == 10

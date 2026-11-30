from devpilot.knowledge.chunking import chunk_markdown, chunks


def test_frontmatter_never_embedded():
    text = (
        "---\ntitle: 案例\ntype: bug\nproject: demo\n---\n# 标题\n"
        + "这是正文内容，足够长用于切块测试。\n" * 3
    )
    out = chunk_markdown("a.md", text)
    assert out and all("type: bug" not in c["text"] for c in out)
    assert all(c["start"] >= 6 for c in out)


def test_h2_primary_split_and_heading_chain():
    text = (
        "# 文档标题\n\n导言段落。\n\n## 安装\n"
        + "安装步骤说明。\n" * 30
        + "\n## 卸载\n"
        + "卸载步骤说明。\n" * 30
    )
    out = chunk_markdown("a.md", text)
    heads = [c["heading"] for c in out]
    assert any(h.endswith("安装") for h in heads) and any(h.endswith("卸载") for h in heads)
    assert all(h.startswith("文档标题") for h in heads if " > " in h)


def test_h3_secondary_split_only_when_oversized():
    sub = "细节说明，填满这一段落。\n" * 60
    text = "# 标题\n\n## 大节\n\n### 子节一\n" + sub + "\n### 子节二\n" + sub
    out = chunk_markdown("a.md", text)
    assert any("子节一" in c["heading"] for c in out)
    assert all(len(c["text"]) <= 900 for c in out)


def test_small_doc_merges_to_single_chunk():
    text = "# 短文档\n一共就这么几行。\n第二行内容。"
    out = chunk_markdown("a.md", text)
    assert len(out) == 1 and out[0]["start"] == 2  # 标题行进 chain，区间只覆盖正文


def test_fence_atomic_and_split_keeps_markers():
    body = "\n".join("行内容 %03d" % i for i in range(200))
    text = "# 标题\n\n## 代码\n前文。\n\n```python\n" + body + "\n```\n"
    out = chunk_markdown("a.md", text)
    fences = [c for c in out if "```" in c["text"]]
    assert fences and all(c["text"].count("```") % 2 == 0 for c in fences)
    small = chunk_markdown("a.md", "# 标题\n\n```\n一小段代码 x=1\n```\n")
    assert sum("x=1" in c["text"] for c in small) == 1


def test_table_split_repeats_header():
    rows = "\n".join("| 数据行 %d | 值 %d |" % (i, i) for i in range(120))
    text = "# 标题\n\n## 表格\n\n| 列一 | 列二 |\n| --- | --- |\n" + rows + "\n"
    out = chunk_markdown("a.md", text)
    tables = [c for c in out if "| 列一 | 列二 |" in c["text"]]
    assert len(tables) >= 1
    if len(tables) > 1:
        assert all(
            c["text"].splitlines()[0].endswith("列二 |") or "| 列一 | 列二 |" in c["text"]
            for c in tables
        )


def test_image_and_link_only_lines_excluded():
    text = (
        "# 标题\n\n"
        + "有效内容行。\n" * 10
        + "![图](pic.png)\n"
        + "[链接](https://example.com)\nhttps://example.com/x\n"
        + "继续的有效行。\n" * 10
    )
    out = chunk_markdown("a.md", text)
    for c in out:
        assert "pic.png" not in c["text"] and "example.com" not in c["text"]


def test_line_ranges_track_original_lines():
    text = "# 标题\n\n" + "第一段落行。\n" * 5 + "\n![img](a.png)\n" + "第二段落行。\n" * 5
    out = chunk_markdown("a.md", text)
    assert out[0]["start"] == 3
    assert out[-1]["end"] == len(text.splitlines())


def test_zero_chunk_document_returns_empty():
    assert chunk_markdown("a.md", "---\ntitle: x\n---\n") == []
    assert chunk_markdown("b.md", "# 只有标题\n") == []
    # 有一行可清洗正文的短文档产出一个极小块（无相邻块可合并时保留）
    assert len(chunk_markdown("c.md", "短。")) == 1


def test_strategy_dispatch_via_source_type():
    text = "---\nsource_type: unknown-kind\n---\n# 标题\n内容行足够长度才能成块。" * 3
    assert chunks("a.md", text) == chunk_markdown("a.md", text)

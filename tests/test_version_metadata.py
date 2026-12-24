import hashlib
import sqlite3

from devpilot.knowledge.search import _score_candidate

DOC = """---
status: 已解决
applies_to: v2.x 接口
valid_until: 2027-01-01
---
接口报错排查步骤
"""


def _db(tmp_path, content=DOC):
    db = sqlite3.connect(tmp_path / "s.sqlite3")
    db.execute("CREATE TABLE docs(path TEXT PRIMARY KEY,sha TEXT,content TEXT)")
    db.execute(
        "INSERT INTO docs VALUES(?,?,?)",
        ("项目/A/接口报错排查.md", hashlib.sha256(content.encode()).hexdigest(), content),
    )
    return db


CFG = {
    "include_deprecated": False,
    "title_bonus": 1.0,
    "resolved_bonus": 1.0,
    "coverage_weight": 1.0,
    "identifier_bonus": 1.0,
}


def _score(db):
    return _score_candidate(
        "项目/A/接口报错排查.md",
        0,
        db,
        {"项目/A/接口报错排查.md"},
        "",
        "",
        ["接口", "报错"],
        ["接口", "报错"],
        "接口报错",
        CFG,
    )


def test_applies_to_and_valid_until_pass_through(tmp_path):
    result = _score(_db(tmp_path))
    assert result is not None
    assert result["applies_to"] == "v2.x 接口"
    assert result["valid_until"] == "2027-01-01"


def test_missing_version_fields_default_empty(tmp_path):
    content = "---\nstatus: 已解决\n---\n排查步骤\n"
    db = sqlite3.connect(tmp_path / "s2.sqlite3")
    db.execute("CREATE TABLE docs(path TEXT PRIMARY KEY,sha TEXT,content TEXT)")
    db.execute(
        "INSERT INTO docs VALUES(?,?,?)",
        ("项目/A/接口报错排查.md", hashlib.sha256(content.encode()).hexdigest(), content),
    )
    result = _score(db)
    assert result is not None
    assert result["applies_to"] == ""
    assert result["valid_until"] == ""


def test_body_code_example_does_not_inject_metadata(tmp_path):
    content = "---\nstatus: 已解决\n---\n排查步骤\n\n示例配置：\n\n```yaml\napplies_to: v9.9 伪造\nvalid_until: 1999-01-01\nsuperseded_by: 伪造路径\n```\n"
    db = sqlite3.connect(tmp_path / "s3.sqlite3")
    db.execute("CREATE TABLE docs(path TEXT PRIMARY KEY,sha TEXT,content TEXT)")
    db.execute(
        "INSERT INTO docs VALUES(?,?,?)",
        ("项目/A/接口报错排查.md", hashlib.sha256(content.encode()).hexdigest(), content),
    )
    result = _score(db)
    assert result is not None
    assert result["applies_to"] == ""
    assert result["valid_until"] == ""
    assert result["superseded_by"] == ""


def test_deprecated_drop_is_counted_in_cfg(tmp_path):
    content = "---\nstatus: 已废止\n---\n旧排查步骤 接口报错\n"
    db = sqlite3.connect(tmp_path / "s4.sqlite3")
    db.execute("CREATE TABLE docs(path TEXT PRIMARY KEY,sha TEXT,content TEXT)")
    db.execute(
        "INSERT INTO docs VALUES(?,?,?)",
        ("项目/A/接口报错排查.md", hashlib.sha256(content.encode()).hexdigest(), content),
    )
    cfg = dict(CFG)
    result = _score_candidate(
        "项目/A/接口报错排查.md",
        0,
        db,
        {"项目/A/接口报错排查.md"},
        "",
        "",
        ["接口", "报错"],
        ["接口", "报错"],
        "接口报错",
        cfg,
    )
    assert result is None
    assert cfg["deprecated_dropped"] == 1


def test_markdown_divider_start_is_not_frontmatter(tmp_path):
    # 以 ----（Markdown 分隔线）开头的存量文档不是 frontmatter，
    # 其下方正文里的 status: 已废止 仍应按历史行为生效。
    content = "----\n\n旧文档正文\n\n---\n\nstatus: 已废止\n接口报错\n"
    db = sqlite3.connect(tmp_path / "s5.sqlite3")
    db.execute("CREATE TABLE docs(path TEXT PRIMARY KEY,sha TEXT,content TEXT)")
    db.execute(
        "INSERT INTO docs VALUES(?,?,?)",
        ("项目/A/接口报错排查.md", hashlib.sha256(content.encode()).hexdigest(), content),
    )
    cfg = dict(CFG)
    result = _score_candidate(
        "项目/A/接口报错排查.md",
        0,
        db,
        {"项目/A/接口报错排查.md"},
        "",
        "",
        ["接口", "报错"],
        ["接口", "报错"],
        "接口报错",
        cfg,
    )
    assert result is None  # 全文模式下废止仍生效
    assert cfg["deprecated_dropped"] == 1

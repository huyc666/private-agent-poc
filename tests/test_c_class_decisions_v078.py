"""v0.78 / PLAN P13：P11 C 类三项业务裁决的文档与代码契约断言。

只读文档与源码，不启动服务、不调模型。目的是防止裁决结论被静默改写、
或被改到与实现不符（知识库判定链、观测默认值、评测语料）。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    path = ROOT / rel
    assert path.exists(), f"缺少文件：{rel}"
    return path.read_text(encoding="utf-8")


def test_decisions_document_covers_three_items():
    text = _read("docs/reviews/c-class-decisions.md")
    for heading in ("## C1 ", "## C2 ", "## C3 "):
        assert heading in text, f"裁决文档缺少小节 {heading}"
    assert "5/5" in text and "100%" in text
    assert "1175.5" in text and "207.6" in text
    assert "5.7" in text and "1.59" in text
    assert "关闭状态" in text


def test_pro_eval_corpus_matches_tool():
    text = _read("docs/reviews/c-class-decisions.md")
    for case in ("contract", "expense-deadline", "procurement", "reception", "travel"):
        assert case in text, f"裁决文档缺少评测用例 {case}"
    assert "eval_pack_drafts.py" in text
    assert (ROOT / "tools" / "eval_pack_drafts.py").exists()
    assert "--model deepseek-v4-pro" in text


def test_kb_grading_matches_implementation():
    text = _read("docs/reviews/c-class-decisions.md")
    kb_access = _read("server/kb_access.py")
    custom_tools = _read("server/custom_tools.py")

    assert "def kb_allowed" in kb_access
    assert "def pack_scope_denied" in custom_tools

    for level in ("L1", "L2", "L3", "L4"):
        assert level in text, f"裁决文档缺少 {level} 定级"
    for field in ("allowed_departments", "allowed_roles", "knowledge_bases"):
        assert field in text
        assert field in custom_tools or field in kb_access

    # 三个现役库的实际声明必须与文档口径一致
    for pack, kb in (
        ("packs/core-knowledge/pack.yaml", "common"),
        ("packs/kb-demo/pack.yaml", "hr"),
        ("packs/kb-finance-demo/pack.yaml", "finance"),
    ):
        yaml_text = _read(pack)
        assert kb in yaml_text, f"{pack} 未声明知识库 {kb}"
        assert kb in text, f"裁决文档缺少知识库 {kb}"


def test_telemetry_defaults_off():
    text = _read("docs/reviews/c-class-decisions.md")
    telemetry = _read("server/telemetry.py")
    assert 'os.environ.get("LANGFUSE_ENABLED", "false")' in telemetry
    assert "默认关闭" in text
    assert "30 天" in text
    assert "CHANGEME" in text
    assert "NEXTAUTH_SECRET" in text and "ENCRYPTION_KEY" in text


def test_retention_policy_covers_all_data_kinds():
    text = _read("docs/reviews/c-class-decisions.md")
    audit = _read("server/audit.py")
    assert "CAPACITY = 100_000" in audit
    for token in ("audit_log", "usage_records", "LOG_RETENTION_DAYS",
                  "BACKUP_RETENTION_DAYS", "trace"):
        assert token in text, f"裁决文档缺少保留口径 {token}"


def test_summary_marks_c_class_closed():
    summary = _read("docs/reviews/production-readiness-summary.md")
    assert "C 类三条已全部关闭" in summary
    assert "c-class-decisions.md" in summary
    c_section = summary.split("### C. 业务决策项", 1)[1]
    assert "v0.78" in c_section


def test_plan_marks_p13_delivered():
    plan = _read("docs/PLAN.md")
    assert "## P13" in plan
    section = plan.split("## P13", 1)[1].split("## 关键依赖链", 1)[0]
    for item in ("13.1", "13.2", "13.3"):
        assert item in section, f"PLAN P13 缺少 {item}"
    assert section.count("✅") >= 3


def test_readme_records_v078():
    readme = _read("README.md")
    assert "**版本：v0.78**" in readme
    assert "**v0.78**" in readme
    assert "c-class-decisions.md" in readme
    assert "C 类业务裁决" in readme

"""v0.77 / PLAN P12：四本上线后运维手册的完备性断言。

这些用例只读文档，不改任何配置；目的是防止手册被误删、被改到与代码
契约脱节（密钥名、检查项 id、错误码、端点路径、页签）。
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    path = ROOT / rel
    assert path.exists(), f"缺少文档：{rel}"
    return path.read_text(encoding="utf-8")


def test_key_rotation_covers_all_secret_kinds():
    text = _read("docs/KEY_ROTATION.md")
    for key in (
        "PACK_SIGNING_KEY",
        "LLM_API_KEY",
        "POSTGRES_PASSWORD",
        "SANDBOX_AUTH_TOKEN",
        "PAP_CONNECTOR_IM_SECRET",
        "LDAP_BIND_PASSWORD",
        "LANGFUSE_SECRET_KEY",
        "AUTH_BOOTSTRAP_ADMIN",
    ):
        assert key in text, f"密钥轮换手册缺少 {key}"
    assert "tools/sign_pack.py --all" in text
    assert "轮换记录" in text


def test_sandbox_ops_matches_compose_contract():
    text = _read("docs/SANDBOX_OPS.md")
    compose = _read("docker/docker-compose.sandbox.yml")
    for flag in ("read_only: true", "no-new-privileges", "pids_limit", "mem_limit", "cpus"):
        assert flag in compose
        assert flag.split(":")[0].strip() in text or flag in text, f"沙箱手册缺少 {flag}"
    assert "127.0.0.1:9001" in text
    assert "iptables" in text
    assert "/modules" in text
    assert "sandbox-down" in text
    assert "SANDBOX_RUN_TIMEOUT" in text
    assert "requirements.pack.txt" in text


def test_fde_troubleshooting_lists_preflight_ids():
    text = _read("docs/FDE_TROUBLESHOOTING.md")
    preflight = _read("server/preflight.py")
    for check_id in (
        "llm.mock",
        "auth.cookie_secure",
        "secrets.pack_signing",
        "packs.trust",
        "sandbox.local_exec",
        "connectors.inbound_secret",
        "db.checkpointer",
        "backup.latest_verified",
        "capacity.model_prices",
        "supply.lock",
    ):
        assert check_id in preflight
        assert check_id in text, f"排障手册缺少检查项 {check_id}"
    for code in ("message_too_long", "concurrency_limit", "quota_exceeded",
                 "turn_timeout", "model_timeout", "service_unavailable"):
        assert code in text, f"排障手册缺少错误码 {code}"
    for readiness in ("state_db", "usage_db", "checkpointer", "file_assets",
                      "model", "sandbox", "scheduler", "approval_worker"):
        assert readiness in text, f"排障手册缺少 readiness 项 {readiness}"


def test_console_guide_covers_every_tab():
    text = _read("docs/CONSOLE_GUIDE.md")
    html = _read("web/console.html")
    tabs = [
        "用户与 Key 管理", "审计日志", "会话记录", "用量报表", "包管理",
        "上传文件", "产出文件", "包市场", "流程实例", "流程草稿",
        "包草稿", "企业连接器", "代码沙箱", "系统日志", "生产自检",
        "审批", "记忆管理",
    ]
    for tab in tabs:
        assert tab in html, f"控制台页面缺少页签 {tab}"
        assert tab in text, f"控制台手册缺少页签 {tab}"
    for endpoint in (
        "/api/admin/users",
        "/api/admin/packs",
        "/api/admin/sandbox/rebuild",
        "/api/admin/preflight",
        "/api/audit",
        "/api/usage/departments.csv",
    ):
        assert endpoint in text, f"控制台手册缺少端点 {endpoint}"
    assert "setrole" not in text.replace("没有** `setrole`", "")


@pytest.mark.parametrize(
    "entry",
    ["docs/KEY_ROTATION.md", "docs/SANDBOX_OPS.md",
     "docs/FDE_TROUBLESHOOTING.md", "docs/CONSOLE_GUIDE.md"],
)
def test_manuals_are_indexed(entry):
    readme = _read("README.md")
    assert entry.split("/", 1)[1] in readme, f"README 未索引 {entry}"


def test_plan_marks_p12_delivered():
    plan = _read("docs/PLAN.md")
    assert "## P12" in plan
    section = plan.split("## P12", 1)[1].split("## 关键依赖链", 1)[0]
    for item in ("12.1", "12.2", "12.3", "12.4", "12.5"):
        assert item in section
    assert section.count("✅") >= 5

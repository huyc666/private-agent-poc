"""隔离的浏览器验收服务器：仅供 Playwright，默认使用临时数据目录。"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--root", default="")
    args = parser.parse_args()
    project = Path(__file__).resolve().parent.parent
    root = Path(args.root).resolve() if args.root else Path(
        tempfile.mkdtemp(prefix="pap_frontend_e2e_"))
    root.mkdir(parents=True, exist_ok=True)
    workspace = root / "workspace"
    for directory in (workspace, root / "packs", root / "skills", root / "tools",
                      root / "connectors", root / "logs"):
        directory.mkdir(parents=True, exist_ok=True)
    values = {
        "STATE_DB": str(root / "state.db"),
        "USAGE_DB": str(root / "usage.db"),
        "MOCK_LLM": "true",
        "LLM_BASE_URL": "http://127.0.0.1:9/v1",
        "LLM_API_KEY": "EMPTY",
        "MEMORY_DEDUP_TIMEOUT": "1",
        "AUTH_ENABLED": "true",
        "MCP_ENABLED": "false",
        "TOOL_WORKSPACE": str(workspace),
        "UPLOADS_DIR": str(workspace / "uploads"),
        "OUTPUTS_DIR": str(workspace / "outputs"),
        "KB_HOME": str(root / "kb"),
        "SKILLS_DIR": str(root / "skills"),
        "PERSONAL_SKILLS_DIR": str(root / "skills_personal"),
        "CUSTOM_TOOLS_DIR": str(root / "tools"),
        "PERSONAL_CUSTOM_TOOLS_DIR": str(root / "tools_personal"),
        "PACKS_DIR": str(root / "packs"),
        "ORCHESTRATIONS_DIR": str(root / "orchestrations"),
        "PERSONAL_ORCHESTRATIONS_DIR": str(root / "orchestrations_personal"),
        "ORCHESTRATION_DRAFTS_DIR": str(root / "orchestration_drafts"),
        "CONNECTORS_DIR": str(root / "connectors"),
        "CONNECTORS_ENABLED": "true",
        "PACK_MARKET_INDEX_DIR": str(root / "packs_market"),
        "LOG_DIR": str(root / "logs"),
        "LANGFUSE_ENABLED": "false",
        "SANDBOX_URL": "",
        "PACK_SIGNING_KEY": "",
        "AUTH_BOOTSTRAP_ADMIN": "",
        "APPROVAL_WORKER_INTERVAL": "3600",
        "RERANK_ENABLED": "false",
        "RERANK_SERVICE_URL": "",
    }
    os.environ.update(values)
    sys.path.insert(0, str(project))
    sys.path.insert(0, str(project / "server"))

    from docx import Document
    from server import auth

    password = "{{E2E_PASSWORD_ab12cd34}}"
    for username, role in (("e2e-admin", "admin"), ("e2e-approver", "approver"),
                           ("e2e-user", "user")):
        assert auth.add_user(username, role) is not None
        assert auth.set_password(username, password)
    kb = root / "kb" / "rules"
    kb.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.add_paragraph("费用报销验收条款：测试文档。")
    document.add_paragraph("<img src=x onerror=alert(document.domain)>")
    document.add_paragraph("<script>window.__docxXss='executed'</script>")
    document.save(kb / "rules.docx")
    pack = root / "packs" / "e2e-knowledge"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "pack.yaml").write_text(
        "name: e2e-knowledge\nversion: 1.0.0\n"
        "knowledge_bases: [rules]\n"
        "allowed_roles: [admin, approver, user]\n",
        encoding="utf-8")

    fixture = {
        "root": str(root), "password": password,
        "users": {"admin": "e2e-admin", "approver": "e2e-approver", "user": "e2e-user"},
        "kb": "rules", "doc": "rules.docx",
    }
    fixture_path = root / "fixture.json"
    fixture_path.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    print("PAP_E2E_FIXTURE=" + str(fixture_path), flush=True)

    import uvicorn
    try:
        uvicorn.run("server.main:app", host="127.0.0.1", port=args.port,
                    log_level="warning", access_log=False)
    finally:
        if not args.root:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()

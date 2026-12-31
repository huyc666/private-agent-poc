"""PLAN 24.1：架构清单、依赖方向与前端消费映射。"""
import ast
import json
from pathlib import Path

from server.main import app


ROOT = Path(__file__).resolve().parent.parent
METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name, 0
        elif isinstance(node, ast.ImportFrom):
            yield node, node.module or "", node.level


def test_ac1_route_inventory_and_openapi_operation_count():
    route_modules = sorted(
        path for path in (ROOT / "server/routes").glob("*.py")
        if path.name != "__init__.py")
    schema = app.openapi()
    operations = sum(
        len(METHODS.intersection(item)) for item in schema["paths"].values())
    assert len(route_modules) == 19
    assert len(schema["paths"]) == 89
    assert operations == 96


def test_ac1_routes_do_not_import_server_main():
    offenders = []
    for path in (ROOT / "server/routes").glob("*.py"):
        for node, module, level in _imports(path):
            if level == 0 and (
                    module == "server.main" or module.startswith("server.main.")):
                offenders.append(f"{path.name}:{node.lineno}:{module}")
            if isinstance(node, ast.ImportFrom) and module == "server":
                if any(alias.name == "main" for alias in node.names):
                    offenders.append(f"{path.name}:{node.lineno}:server.main")
    assert offenders == []


def test_ac1_contracts_are_pydantic_only_and_do_not_import_runtime_server():
    offenders = []
    for path in (ROOT / "server/contracts").glob("*.py"):
        for node, module, level in _imports(path):
            if level > 1:
                offenders.append(f"{path.name}:{node.lineno}:relative-level-{level}")
            if level == 0 and (module == "server" or module.startswith("server.")):
                offenders.append(f"{path.name}:{node.lineno}:{module}")
    assert offenders == []


def test_ac1_architecture_document_covers_all_public_modules():
    document = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    route_modules = [
        path.stem for path in (ROOT / "server/routes").glob("*.py")
        if path.name != "__init__.py"]
    for name in route_modules:
        assert f"server/routes/{name}.py" in document
    for name in ("agent", "orchestration", "schedulers", "packs", "pack_draft"):
        assert f"server/{name}/" in document
    for boundary in ("24.1", "24.2", "24.5", "24.6", "24.7"):
        assert boundary in document


def test_ac2_frontend_consumption_map_matches_openapi_fields():
    document = (ROOT / "docs/api/COMPATIBILITY.md").read_text(encoding="utf-8")
    for consumer in (
            "web/assets/chat/main.js", "web/assets/console/main.js",
            "web/assets/console/capacity.js"):
        assert consumer in document
    schemas = app.openapi()["components"]["schemas"]
    for model, fields in {
            "LoginResponse": {"token", "expires_at", "identity"},
            "ApprovalListResponse": {"approvals"},
            "KbInventoryResponse": {"libraries", "declared_missing"},
            "KbSearchPreviewResponse": {"fused", "mode", "doc_acl"},
            "CapacityMetricsResponse": {
                "recent_runs", "model_admission", "business", "scheduler",
                "gpu_vllm", "scaling_rules"},
    }.items():
        assert fields <= set(schemas[model]["properties"])


def test_ac3_current_snapshot_matches_application_without_writing_it():
    snapshot = json.loads(
        (ROOT / "docs/api/openapi.json").read_text(encoding="utf-8"))
    assert snapshot == app.openapi()

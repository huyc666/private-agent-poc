"""PLAN 24.1：核心 HTTP/SSE 契约与兼容基线。"""
import importlib
import json
from pathlib import Path

import pytest

from server import auth
from server.contracts.auth import (
    HealthResponse, LoginResponse, PublicHealthResponse)
from server.contracts.common import ErrorResponse, OkResponse
from server.main import app
from server.packs import registry as packs_registry


ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "docs/api/baselines/openapi-v0.105.json"

CHAT_EVENT_MODELS = (
    "ChatSessionEvent", "ChatReasoningEvent", "ChatTokenEvent", "ChatToolEvent",
    "ChatProgressEvent", "ChatCitationsEvent", "ChatUiCardEvent",
    "ChatApprovalRequiredEvent", "ChatApprovalPendingEvent", "ChatDoneEvent",
    "ChatErrorEvent",
)


def _json_schema(schema: dict, path: str, method: str, status: str = "200") -> dict:
    return schema["paths"][path][method]["responses"][status]["content"][
        "application/json"]["schema"]


def _ref_name(schema: dict) -> str:
    return schema["$ref"].rsplit("/", 1)[-1]


def test_ac2_health_and_auth_openapi_contracts():
    schema = app.openapi()

    health_schema = _json_schema(schema, "/api/health", "get")
    health_variants = health_schema.get("oneOf") or health_schema["anyOf"]
    assert {_ref_name(item) for item in health_variants} == {
        "PublicHealthResponse", "HealthResponse"}
    assert _ref_name(_json_schema(
        schema, "/api/auth/login", "post")) == "LoginResponse"
    assert _ref_name(_json_schema(
        schema, "/api/auth/login", "post", "400")) == "ErrorResponse"
    assert _ref_name(_json_schema(
        schema, "/api/auth/login", "post", "401")) == "ErrorResponse"
    assert _ref_name(_json_schema(
        schema, "/api/auth/logout", "post")) == "OkResponse"


def test_ac3_v0105_baseline_covers_whole_application():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    methods = {"get", "post", "put", "patch", "delete", "head", "options"}
    operations = sum(
        len(methods.intersection(item)) for item in baseline["paths"].values())

    assert len(baseline["paths"]) == 89
    assert operations == 96
    assert methods.intersection(baseline["paths"]["/api/health"]) == {"get"}


def test_ac4_health_and_auth_real_payloads(client_factory, make_user):
    key = make_user("contract-user", role="admin")
    assert auth.set_password("contract-user", "contract-password-1")

    with client_factory() as api:
        public = api.get("/api/health")
        assert public.status_code == 200
        PublicHealthResponse.model_validate(public.json())

        full = api.get("/api/health", headers={"Authorization": f"Bearer {key}"})
        assert full.status_code == 200
        assert HealthResponse.model_validate(full.json()).identity.username == \
            "contract-user"

        denied = api.post("/api/auth/login", json={
            "username": "contract-user", "password": "wrong-password"})
        assert denied.status_code == 401
        ErrorResponse.model_validate(denied.json())

        logged_in = api.post("/api/auth/login", json={
            "username": "contract-user", "password": "contract-password-1"})
        assert logged_in.status_code == 200
        login = LoginResponse.model_validate(logged_in.json())
        assert login.token.startswith("pat-")
        assert "httponly" in logged_in.headers["set-cookie"].lower()

        logged_out = api.post("/api/auth/logout", headers={
            "Authorization": f"Bearer {login.token}"})
        assert logged_out.status_code == 200
        assert OkResponse.model_validate(logged_out.json()).ok is True


def test_ac2_chat_sse_openapi_contract():
    schema = app.openapi()
    response = schema["paths"]["/api/chat"]["post"]["responses"]["200"]
    assert set(response["content"]) == {"text/event-stream"}
    event_schema = response["content"]["text/event-stream"]["schema"]
    assert {_ref_name(item) for item in event_schema["oneOf"]} == set(
        CHAT_EVENT_MODELS)
    assert schema["paths"]["/api/chat"]["post"]["x-sse-events"] == [
        "session", "reasoning", "token", "tool", "progress", "citations",
        "ui_card", "approval_required", "approval_pending", "done", "error"]
    assert schema["paths"]["/api/chat"]["post"]["x-error-codes"] == [
        "database_unavailable", "quota_exceeded", "model_admission_unavailable",
        "model_admission_timeout", "model_admission_invalid_kind",
        "model_timeout", "turn_timeout"]
    for status in ("401", "403", "413", "429", "503"):
        assert _ref_name(_json_schema(
            schema, "/api/chat", "post", status)) == "ErrorResponse"


@pytest.mark.parametrize("model_name,payload", [
    ("ChatSessionEvent", {"type": "session", "session_id": "abc123"}),
    ("ChatReasoningEvent", {"type": "reasoning", "content": "思考中"}),
    ("ChatTokenEvent", {"type": "token", "content": "答复"}),
    ("ChatToolEvent", {"type": "tool", "status": "start", "name": "kb_search"}),
    ("ChatProgressEvent", {"type": "progress", "status": "running", "step": "collect"}),
    ("ChatCitationsEvent", {"type": "citations", "citations": [{"kb": "rules"}]}),
    ("ChatUiCardEvent", {"type": "ui_card", "card": {"kind": "table"}}),
    ("ChatApprovalRequiredEvent", {"type": "approval_required", "approval_id": "a-1", "tool": "kb_search", "args": {}}),
    ("ChatApprovalPendingEvent", {"type": "approval_pending", "approval_id": "a-1", "tool": "kb_search"}),
    ("ChatDoneEvent", {"type": "done", "usage": {"total_tokens": 3}}),
    ("ChatErrorEvent", {"type": "error", "content": "失败"}),
])
def test_ac4_sse_real_shape_samples(model_name, payload):
    contracts = importlib.import_module("server.contracts.chat")
    model = getattr(contracts, model_name)
    assert model.model_validate(payload).type == payload["type"]


def test_ac4_chat_stream_integration_validates_every_data_event(
        client_factory, make_user):
    from server.contracts.chat import validate_event_json
    key = make_user("contract-stream-user", role="user")
    events = []
    with client_factory() as api:
        with api.stream(
                "POST", "/api/chat", json={"message": "契约流式测试"},
                headers={"Authorization": f"Bearer {key}"}) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            for line in response.iter_lines():
                if line.startswith("data: "):
                    events.append(validate_event_json(line[len("data: "):]))
    event_types = [event.type for event in events]
    assert "session" in event_types
    assert "token" in event_types
    assert event_types[-1] == "done"


def test_ac2_kb_openapi_contracts():
    schema = app.openapi()
    for path, method, response, status in (
            ("/api/kb/mine", "get", "VisibleKbResponse", "200"),
            ("/api/admin/kb", "get", "KbInventoryResponse", "200"),
            ("/api/admin/kb", "post", "KbCreateResponse", "200"),
            ("/api/admin/kb/{name}/search", "get", "KbSearchPreviewResponse", "200")):
        assert _ref_name(_json_schema(schema, path, method, status)) == response
    for path, method, status in (
            ("/api/kb/mine", "get", "401"),
            ("/api/admin/kb", "get", "401"),
            ("/api/admin/kb", "get", "403"),
            ("/api/admin/kb", "post", "400"),
            ("/api/admin/kb/{name}/search", "get", "400"),
            ("/api/admin/kb/{name}/search", "get", "404")):
        assert _ref_name(_json_schema(
            schema, path, method, status)) == "ErrorResponse"


def test_ac4_kb_real_payloads(client_factory, make_user, monkeypatch):
    from server import config, kb_admin, packs
    contracts = importlib.import_module("server.contracts.kb")
    make_user("contract-kb-admin", role="admin")
    auth.set_password("contract-kb-admin", "contract-password-1")
    (config.KB_HOME / "empty").mkdir(parents=True)
    monkeypatch.setattr(packs_registry, "list_packs", lambda: [])
    monkeypatch.setattr(packs_registry, "enabled_packs", lambda: [])

    with client_factory() as api:
        assert api.get("/api/kb/mine").status_code == 401
        api.headers.update({"Authorization": "Bearer invalid"})
        assert api.get("/api/admin/kb").status_code == 401
        api.headers.clear()
        login = api.post("/api/auth/login", json={
            "username": "contract-kb-admin", "password": "contract-password-1"})
        api.cookies.set("pap_token", login.cookies["pap_token"])

        visible = api.get("/api/kb/mine")
        assert visible.status_code == 200
        assert contracts.VisibleKbResponse.model_validate(visible.json()).count == 0

        headers = {"X-Requested-With": "XMLHttpRequest"}
        created = api.post("/api/admin/kb", json={"name": "rules"}, headers=headers)
        assert created.status_code == 200
        contracts.KbCreateResponse.model_validate(created.json())
        duplicate = api.post("/api/admin/kb", json={"name": "rules"}, headers=headers)
        assert duplicate.status_code == 400
        ErrorResponse.model_validate(duplicate.json())

        inventory = api.get("/api/admin/kb")
        assert inventory.status_code == 200
        parsed = contracts.KbInventoryResponse.model_validate(inventory.json())
        assert {lib.name for lib in parsed.libraries} == {"empty", "rules"}

        (config.KB_HOME / "rules" / "rules.md").write_text("年假五天", encoding="utf-8")
        kb_admin.rebuild_library("rules")
        preview = api.get("/api/admin/kb/rules/search", params={"q": "年假"})
        assert preview.status_code == 200
        result = contracts.KbSearchPreviewResponse.model_validate(preview.json())
        assert result.fused and result.mode == "bm25"
        assert result.fused[0].doc == "rules.md"
        missing = api.get("/api/admin/kb/missing/search", params={"q": "年假"})
        assert missing.status_code == 404
        ErrorResponse.model_validate(missing.json())


def test_ac4_approval_capacity_openapi_contracts():
    schema = app.openapi()
    for path, method, name in (
            ("/api/approvals", "get", "ApprovalListResponse"),
            ("/api/approve", "post", "ApprovalDecisionResponse"),
            ("/api/approvals/{aid}/retry", "post", "ApprovalDecisionResponse")):
        assert _ref_name(_json_schema(schema, path, method)) == name
    for path, method, status in (
            ("/api/approve", "post", "403"),
            ("/api/approve", "post", "409"),
            ("/api/approvals/{aid}/retry", "post", "403"),
            ("/api/approvals/{aid}/retry", "post", "404")):
        assert _ref_name(_json_schema(
            schema, path, method, status)) == "ApprovalDecisionResponse"
    assert schema["paths"]["/api/approve"]["post"]["x-error-codes"] == [
        "forbidden", "conflict", "not_found_or_decided"]
    assert schema["paths"]["/api/approvals/{aid}/retry"]["post"][
        "x-error-codes"] == ["forbidden", "not_retryable"]

    capacity_schema = _json_schema(schema, "/api/admin/capacity/metrics", "get")
    variants = capacity_schema.get("oneOf") or capacity_schema["anyOf"]
    assert {_ref_name(item) for item in variants} == {
        "CapacityMetricsResponse", "CapacityLedgerResponse"}
    assert "session_id" not in schema["components"]["schemas"]["CapacityRun"].get(
        "properties", {})


def test_ac4_approval_real_payloads(client_factory, make_user):
    from server import approval
    contracts = importlib.import_module("server.contracts.approval")
    approver_key = make_user("contract-approver", role="approver")
    user_key = make_user("contract-requester", role="user")
    with client_factory() as api:
        api.headers.update({"Authorization": f"Bearer {user_key}"})
        listed = api.get("/api/approvals")
        assert listed.status_code == 200
        assert listed.json() == {"approvals": []}
        contracts.ApprovalListResponse.model_validate(listed.json())
        rejected_aid = approval.create_direct_approval(
            "kb_grant", {"kb": "rules"}, "contract-requester")
        forbidden = api.post("/api/approve", json={
            "approval_id": rejected_aid, "approve": True})
        assert forbidden.status_code == 403
        contracts.ApprovalDecisionResponse.model_validate(forbidden.json())
        retry_forbidden = api.post("/api/approvals/missing/retry")
        assert retry_forbidden.status_code == 403
        contracts.ApprovalDecisionResponse.model_validate(retry_forbidden.json())

        retry_aid = approval.create_approval("file_delete", {"path": "obsolete.txt"})
        api.headers.update({"Authorization": f"Bearer {approver_key}"})
        listed = api.get("/api/approvals")
        parsed = contracts.ApprovalListResponse.model_validate(listed.json())
        rejected_row = next(item for item in parsed.approvals
                            if item.aid == rejected_aid)
        assert rejected_row.args == '{"kb": "rules"}'
        assert rejected_row.decided is None
        decided = api.post("/api/approve", json={
            "approval_id": rejected_aid, "approve": False})
        assert decided.status_code == 200
        assert decided.json() == {"ok": True}
        assert contracts.ApprovalDecisionResponse.model_validate(
            decided.json()).ok is True
        missing = api.post("/api/approve", json={
            "approval_id": "missing", "approve": True})
        assert missing.status_code == 200
        assert missing.json()["error"] == "not_found_or_decided"
        contracts.ApprovalDecisionResponse.model_validate(missing.json())

        assert approval.resolve(retry_aid, True, "contract-approver", "approver") == "ok"
        approval._execute(
            "UPDATE approvals SET resume_state = 'failed' WHERE aid = ?", (retry_aid,))
        retry = api.post(f"/api/approvals/{retry_aid}/retry")
        assert retry.status_code == 200
        assert retry.json() == {"ok": True}
        assert contracts.ApprovalDecisionResponse.model_validate(retry.json()).ok is True
        retried_again = api.post(f"/api/approvals/{retry_aid}/retry")
        assert retried_again.status_code == 404
        contracts.ApprovalDecisionResponse.model_validate(retried_again.json())


def test_ac4_capacity_real_payloads(client_factory, make_user, monkeypatch):
    from server import capacity_metrics
    contracts = importlib.import_module("server.contracts.capacity")
    capacity_metrics.reset_metrics()
    monkeypatch.setattr(capacity_metrics.config, "CAPACITY_SCRAPE_VLLM", False)
    key = make_user("contract-capacity-admin", role="admin")
    with client_factory() as api:
        api.headers.update({"Authorization": f"Bearer {key}"})
        empty = api.get("/api/admin/capacity/metrics")
        assert empty.status_code == 200
        empty_model = contracts.CapacityMetricsResponse.model_validate(empty.json())
        assert empty_model.schema_version == 1
        assert empty_model.recent_runs == []

        capacity_metrics.record_turn_ledger_safe({
            "run_id": "contract-run", "session_id": "do-not-publish",
            "task_id": "do-not-publish", "question": "do-not-publish",
            "status": "ok", "entry_ms": 1.0, "model_wait_ms": 2.0,
            "ttft_ms": 3.0, "gen_ms": 4.0, "tool_ms": 5.0, "turn_ms": 15.0})
        response = api.get("/api/admin/capacity/metrics")
        parsed = contracts.CapacityMetricsResponse.model_validate(response.json())
        assert parsed.recent_runs[0].run_id == "contract-run"
        serialized = json.dumps(response.json()["recent_runs"])
        assert "do-not-publish" not in serialized
        assert "session_id" not in serialized and "question" not in serialized
        ledger = api.get("/api/admin/capacity/metrics",
                         params={"run_id": "contract-run"})
        assert ledger.status_code == 200
        parsed_ledger = contracts.CapacityLedgerResponse.model_validate(ledger.json())
        assert parsed_ledger.ledger.run_id == "contract-run"
        assert parsed_ledger.ledger.missing_reason == {}
        missing = api.get("/api/admin/capacity/metrics", params={"run_id": "missing"})
        assert contracts.CapacityLedgerResponse.model_validate(missing.json()).ledger is None
    capacity_metrics.reset_metrics()


def _contract_fixture() -> dict:
    return {
        "openapi": "3.1.0",
        "info": {"title": "fixture", "version": "1"},
        "paths": {
            "/api/item": {
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "type": "object",
                            "properties": {"name": {"type": "string"}},
                            "required": ["name"],
                        }}},
                    },
                    "responses": {
                        "200": {"content": {"application/json": {"schema": {
                            "$ref": "#/components/schemas/ItemResponse"}}}},
                    },
                },
            },
        },
        "components": {"schemas": {"ItemResponse": {
            "type": "object",
            "properties": {
                "value": {"type": "string"},
                "nested": {"type": "object", "properties": {
                    "count": {"type": "integer"}}},
            },
            "required": ["value"],
        }}},
    }


def _changed(fixture: dict, *path: str, value):
    import copy
    changed = copy.deepcopy(fixture)
    target = changed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return changed


@pytest.mark.parametrize("change,fragment", [
    (lambda doc: doc["paths"].pop("/api/item"), "route_removed"),
    (lambda doc: doc["paths"]["/api/item"].pop("post"), "operation_removed"),
    (lambda doc: doc["paths"]["/api/item"]["post"]["responses"].pop("200"),
     "success_status_removed"),
    (lambda doc: doc["paths"]["/api/item"]["post"]["responses"]["200"][
        "content"].pop("application/json"), "media_type_removed"),
    (lambda doc: doc["paths"]["/api/item"]["post"]["requestBody"]["content"][
        "application/json"]["schema"].update({
            "properties": {"name": {"type": "string"}, "token": {"type": "string"}},
            "required": ["name", "token"]}), "request_required_added"),
    (lambda doc: doc["components"]["schemas"]["ItemResponse"]["properties"].pop(
        "value"), "response_field_removed"),
    (lambda doc: doc["components"]["schemas"]["ItemResponse"]["properties"].update({
        "value": {"type": "integer"}}), "schema_changed"),
    (lambda doc: doc["components"]["schemas"]["ItemResponse"]["properties"].update({
        "value": {"anyOf": [{"type": "string"}, {"type": "null"}]}}),
     "schema_changed"),
    (lambda doc: doc["components"]["schemas"]["ItemResponse"].update({
        "required": []}), "response_field_became_optional"),
    (lambda doc: doc["components"]["schemas"]["ItemResponse"]["properties"][
        "nested"]["properties"].update({"count": {"type": "string"}}),
     "schema_changed"),
])
def test_ac3_diff_blocks_breaking_changes(change, fragment):
    from tools.api_contract import compare_openapi
    old = _contract_fixture()
    new = _contract_fixture()
    change(new)
    report = compare_openapi(old, new)
    assert report["status"] == "breaking"
    assert fragment in {item["code"] for item in report["changes"]}


def test_ac3_unspecified_legacy_object_can_gain_a_descriptive_schema():
    from tools.api_contract import compare_openapi
    old = _contract_fixture()
    new = _contract_fixture()
    old["paths"]["/api/item"]["post"]["responses"]["200"][
        "content"]["application/json"]["schema"] = {"title": "LegacyResponse"}
    new["paths"]["/api/item"]["post"]["responses"]["200"][
        "content"]["application/json"]["schema"] = {
            "type": "object", "title": "ItemList",
            "properties": {"items": {"type": "array"}},
            "required": ["items"],
        }
    result = compare_openapi(old, new)
    assert result["status"] == "compatible"
    assert [change["code"] for change in result["changes"]] == [
        "response_schema_refined"]


def test_ac3_only_placeholder_json_can_be_corrected_to_sse():
    from tools.api_contract import compare_openapi
    old = _contract_fixture()
    response = old["paths"]["/api/item"]["post"]["responses"]["200"]
    response["content"]["application/json"]["schema"] = {"title": "LegacyResponse"}
    new = _changed(old, "paths", "/api/item", "post", "responses", "200", "content",
                   value={"text/event-stream": {"schema": {"type": "string"}}})
    result = compare_openapi(old, new)
    assert result["counts"]["breaking"] == 0
    assert "media_type_corrected" in {item["code"] for item in result["changes"]}

    typed_old = _contract_fixture()
    typed_new = _changed(
        typed_old, "paths", "/api/item", "post", "responses", "200", "content",
        value={"text/event-stream": {"schema": {"type": "string"}}})
    typed_result = compare_openapi(typed_old, typed_new)
    assert typed_result["status"] == "breaking"
    assert "media_type_removed" in {
        item["code"] for item in typed_result["changes"]}


def test_ac3_optional_response_addition_is_compatible():
    from tools.api_contract import compare_openapi
    old = _contract_fixture()
    new = _contract_fixture()
    new["components"]["schemas"]["ItemResponse"]["properties"]["extra"] = {
        "type": "string"}
    report = compare_openapi(old, new)
    assert report["status"] == "compatible"
    assert report["counts"] == {"breaking": 0, "review": 0, "compatible": 1}


def test_ac3_new_sse_event_and_error_code_require_review():
    from tools.api_contract import compare_openapi
    old = _contract_fixture()
    operation = old["paths"]["/api/item"]["post"]
    operation["x-sse-events"] = ["done", "error"]
    old["components"]["schemas"]["ItemResponse"]["properties"]["code"] = {
        "type": "string", "enum": ["failed"]}
    new = _changed(old, "paths", "/api/item", "post", "x-sse-events",
                   value=["done", "error", "progress"])
    new["components"]["schemas"]["ItemResponse"]["properties"]["code"]["enum"] = [
        "failed", "timeout"]
    report = compare_openapi(old, new)
    assert report["status"] == "review"
    assert {"sse_events_changed", "enum_values_added"}.issubset(
        {item["code"] for item in report["changes"]})


def test_ac3_cli_machine_report_and_exit_codes(tmp_path):
    from tools.api_contract import main
    old_path = tmp_path / "old.json"
    new_path = tmp_path / "new.json"
    report_path = tmp_path / "report.json"
    old_path.write_text(json.dumps(_contract_fixture()), encoding="utf-8")
    new_path.write_text(json.dumps(_contract_fixture()), encoding="utf-8")
    assert main(["diff", "--old", str(old_path), "--new", str(new_path),
                 "--json-output", str(report_path)]) == 0
    assert json.loads(report_path.read_text(encoding="utf-8"))["status"] == "compatible"
    new = _contract_fixture()
    new["paths"].pop("/api/item")
    new_path.write_text(json.dumps(new), encoding="utf-8")
    assert main(["diff", "--old", str(old_path), "--new", str(new_path)]) == 1


def test_ac3_export_is_deterministic_and_current_snapshot_matches(tmp_path):
    from tools.api_contract import compare_openapi, main
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    assert main(["export", "--output", str(first)]) == 0
    assert main(["export", "--output", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()
    current = json.loads(first.read_text(encoding="utf-8"))
    snapshot = json.loads((ROOT / "docs/api/openapi.json").read_text(encoding="utf-8"))
    assert compare_openapi(snapshot, current)["changes"] == []

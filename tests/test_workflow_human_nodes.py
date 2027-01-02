"""人工节点：定义校验、用户映射、任务生命周期、对话关键词、执行暂停恢复。

设计口径（2026-11-28）：人工节点必须由真实用户完成，模型不能自确认；
department 留空表示不限部门；审批意图用结构化关键词解析（不走 LLM）。
"""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage

from server import auth, config, human_task_chat, notifications, usage
from server import orchestration as orch
from server.routes import workflow_tasks
from server.auth import users as auth_users
from server.orchestration import human_tasks as orchestration_human_tasks
from server.auth import identity as auth_identity


@pytest.fixture(autouse=True)
def _clean_tasks():
    with orch._HUMAN_TASKS_LOCK:
        orch._HUMAN_TASKS.clear()
    yield
    with orch._HUMAN_TASKS_LOCK:
        orch._HUMAN_TASKS.clear()


def _human_definition(dept: str = "采购部") -> dict:
    return {
        "name": "purchase-flow",
        "version": "1",
        "roles": [
            {"id": "requester", "name": "申请人", "prompt": "提交申请"},
            {"id": "manager", "name": "部门主管", "prompt": "审批采购申请",
             "type": "human",
             "user_mapping": [{"department": dept, "role": "approver"}]},
        ],
        "steps": [
            {"id": "apply", "role": "requester"},
            {"id": "approve", "role": "manager",
             "description": "审批采购申请", "inputs": ["apply"]},
        ],
    }


def test_human_role_requires_user_mapping():
    definition = _human_definition()
    definition["roles"][1].pop("user_mapping")
    errors = orch.validate_definition(definition)
    assert any("缺少 user_mapping" in e for e in errors)


def test_human_role_type_must_be_known():
    definition = _human_definition()
    definition["roles"][1]["type"] = "robot"
    errors = orch.validate_definition(definition)
    assert any("type 必须是 llm/human" in e for e in errors)


@pytest.mark.parametrize("bad_mapping", [
    [{"role": "approver", "username": "alice"}],
    [{"department": "采购部"}],
    [{"role": "approver", "department": 123}],
    [],
])
def test_user_mapping_rejects_invalid_items(bad_mapping):
    definition = _human_definition()
    definition["roles"][1]["user_mapping"] = bad_mapping
    errors = orch.validate_definition(definition)
    assert any("user_mapping" in e for e in errors)


def test_human_definition_with_mapping_passes():
    assert orch.validate_definition(_human_definition()) == []


_USERS = [
    {"username": "alice", "role": "user", "department": "采购部"},
    {"username": "bob", "role": "approver", "department": "采购部"},
    {"username": "carol", "role": "approver", "department": "财务部"},
    {"username": "dave", "role": "approver", "department": ""},
]


def test_resolve_mapping_empty_department_matches_all(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    users = orch.resolve_user_mapping([{"role": "approver"}])
    assert {u["username"] for u in users} == {"bob", "carol", "dave"}


def test_resolve_mapping_department_filters(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    users = orch.resolve_user_mapping(
        [{"role": "approver", "department": "财务部"}])
    assert [u["username"] for u in users] == ["carol"]


def test_resolve_mapping_username_without_department(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    users = orch.resolve_user_mapping([{"username": "alice"}])
    assert [u["username"] for u in users] == ["alice"]


def test_resolve_mapping_dedupes_overlapping_rules(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    users = orch.resolve_user_mapping([
        {"role": "approver", "department": "采购部"},
        {"username": "bob"},
    ])
    assert [u["username"] for u in users] == ["bob"]


def test_resolve_mapping_applicant_department_placeholder(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    users = orch.resolve_user_mapping(
        [{"role": "approver", "department": "申请人所在部门"}], "采购部")
    assert [u["username"] for u in users] == ["bob"]


def test_human_task_lifecycle_complete():
    task_id = orch.create_human_task(
        step_id="approve", role_id="manager", users=[_USERS[1]],
        inputs={}, session_id="s1", step_description="审批采购申请",
        workflow_name="purchase-flow")
    assert orch.get_human_task(task_id)["status"] == "pending"
    assert orch.complete_human_task(task_id, "同意", decision="approve")
    task = orch.get_human_task(task_id)
    assert task["status"] == "completed"
    assert task["decision"] == "approve"
    assert task["workflow_name"] == "purchase-flow"


def test_human_task_cancel_blocks_double_complete():
    task_id = orch.create_human_task(
        step_id="s", role_id="r", users=[], inputs={}, session_id="")
    assert orch.cancel_human_task(task_id)
    assert not orch.complete_human_task(task_id, "同意")


@pytest.mark.parametrize("text,expected", [
    ("同意", "approve"),
    ("我批准这笔采购", "approve"),
    ("不同意，预算超标", "reject"),
    ("驳回：请补充三家比价", "reject"),
    ("已完成采购，发票在附件", "submit"),
    ("今天天气不错", ""),
    ("我可以做什么", ""),
])
def test_parse_action_keywords(text, expected):
    action, _comment, _attachments = human_task_chat.parse_action(text)
    assert action == expected


def test_parse_action_extracts_attachments_and_comment():
    action, comment, attachments = human_task_chat.parse_action(
        "同意，但请补充预算明细。《uploads/财务部/发票.pdf》")
    assert action == "approve"
    assert attachments == ["uploads/财务部/发票.pdf"]
    assert "预算明细" in comment


def test_maybe_handle_completes_single_pending_task(monkeypatch):
    monkeypatch.setattr(notifications, "mark_task_read", lambda *a, **k: 1)
    task_id = orch.create_human_task(
        step_id="approve", role_id="manager", users=[_USERS[1]],
        inputs={}, session_id="s1", step_description="审批采购申请",
        workflow_name="purchase-flow")
    reply = human_task_chat.maybe_handle("同意", "s1", "bob")
    assert reply and "已记录你的处理结果（同意）" in reply
    assert orch.get_human_task(task_id)["status"] == "completed"
    assert orch.get_human_task(task_id)["completed_by"] == "bob"


def test_human_task_reply_only_shows_current_action(monkeypatch):
    monkeypatch.setattr(notifications, "mark_task_read", lambda *a, **k: 1)
    orch.create_human_task(
        step_id="check", role_id="finance", users=[_USERS[1]], inputs={},
        session_id="s1",
        step_description="核对采购申请单、发票、送货单是否齐全，并列出缺失项。",
        workflow_name="purchase-flow")
    reply = human_task_chat.maybe_handle("同意", "s1", "bob")
    assert reply and "核对采购申请单" in reply
    assert "发票" not in reply and "送货单" not in reply


def test_maybe_handle_asks_disambiguation_for_multiple_tasks(monkeypatch):
    monkeypatch.setattr(notifications, "mark_task_read", lambda *a, **k: 1)
    first = orch.create_human_task(
        step_id="a", role_id="manager", users=[_USERS[1]], inputs={},
        session_id="s1", step_description="审批 A", workflow_name="wf")
    second = orch.create_human_task(
        step_id="b", role_id="manager", users=[_USERS[1]], inputs={},
        session_id="s2", step_description="审批 B", workflow_name="wf")
    reply = human_task_chat.maybe_handle("同意", "s3", "bob")
    assert reply and "请指明" in reply
    assert orch.get_human_task(first)["status"] == "pending"
    assert orch.get_human_task(second)["status"] == "pending"
    reply = human_task_chat.maybe_handle(f"同意 {second}", "s3", "bob")
    assert reply and "审批 B" in reply
    assert orch.get_human_task(second)["status"] == "completed"


def test_execute_pauses_on_human_step_and_resumes(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    monkeypatch.setattr(orch.custom_tools, "exec_mode", lambda: "local")
    monkeypatch.setattr(notifications, "create_workflow_task",
                        lambda **kwargs: 1)
    notified: list[set] = []
    monkeypatch.setattr(orchestration_human_tasks, "_notify_workflow_done",
                        lambda participants, *a, **k: notified.append(
                            set(participants)))
    monkeypatch.setattr(orch.STATE, "llm", object())

    definition = _human_definition()
    definition["steps"] = [definition["steps"][1]]
    definition["steps"][0].pop("inputs", None)

    async def _scenario():
        async def _act():
            for _ in range(30):
                await asyncio.sleep(0.05)
                with orch._HUMAN_TASKS_LOCK:
                    ids = [tid for tid, t in orch._HUMAN_TASKS.items()
                           if t["status"] == "pending"
                           and t["step_id"] == "approve"]
                if ids:
                    orch.complete_human_task(ids[0], "同意", decision="approve",
                                             completed_by="bob")
                    return
            raise AssertionError("人工任务未创建")

        actor = asyncio.create_task(_act())
        identity = usage.Identity(username="alice", role="user",
                                  department="采购部", auth_source="local")
        result = await orch.execute(definition, "采购 10 台显示器",
                                    identity=identity, session_id="")
        await actor
        return result

    result = asyncio.run(_scenario())
    assert result["ok"] is True
    assert "同意" in result["outputs"]["approve"]
    # 结束通知只发给实际处理人，不发全部候选人
    assert notified and notified[0] == {"bob"}


def test_execute_human_task_carries_request_and_prior_output(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    monkeypatch.setattr(orch.custom_tools, "exec_mode", lambda: "local")
    monkeypatch.setattr(notifications, "create_workflow_task",
                        lambda **kwargs: 1)
    monkeypatch.setattr(orchestration_human_tasks, "_notify_workflow_done", lambda *a, **k: None)

    class _LLM:
        async def ainvoke(self, messages, config=None):
            return AIMessage(content="申请已提交")

    definition = _human_definition()

    async def _scenario():
        async def _act():
            for _ in range(30):
                await asyncio.sleep(0.05)
                with orch._HUMAN_TASKS_LOCK:
                    pending = [t for t in orch._HUMAN_TASKS.values()
                               if t["status"] == "pending"]
                if pending:
                    task = pending[0]
                    assert task["request"] == "采购 10 台显示器"
                    assert task["params"] == {"item_name": "显示器"}
                    assert task["prior_steps"][0]["step_id"] == "apply"
                    assert "申请已提交" in task["prior_steps"][0]["result"]
                    assert task["attachments"][0]["name"] == "申请单.docx"
                    assert task["attachments"][0]["text"] == "采购申请正文"
                    orch.complete_human_task(
                        task_id=next(tid for tid, t in
                                     orch._HUMAN_TASKS.items() if t is task),
                        result="同意", decision="approve",
                        completed_by="bob")
                    return
            raise AssertionError("人工任务未创建")

        actor = asyncio.create_task(_act())
        identity = usage.Identity(username="alice", role="user",
                                  department="采购部", auth_source="local")
        result = await orch.execute(
            definition, "采购 10 台显示器", identity=identity,
            llm=_LLM(), params={"item_name": "显示器"},
            attachments=[{"name": "申请单.docx",
                          "path": "uploads/mem-user/申请单.docx",
                          "text": "采购申请正文", "chars": 12}])
        await actor
        return result

    result = asyncio.run(_scenario())
    assert result["ok"] is True


def test_request_display_renders_template_labels():
    definition = {
        "task_template": "请复核本次申请。申请物品：{{item_name}}；"
                          "审批是否通过：{{approved}}；材料清单：{{materials}}。"
    }
    text = orch._request_display(
        definition,
        {"item_name": "签字笔", "approved": False, "materials": ""})
    assert text == "申请物品：签字笔\n审批是否通过：否\n材料清单：（未提供）"


def test_request_display_hides_unproduced_future_labels():
    definition = {
        "task_template": "申请物品：{{item_name}}；审批是否通过：{{approved}}；"
                          "发票金额：{{invoice_amount}}；材料清单：{{materials}}。"
    }
    text = orch._request_display(
        definition,
        {"item_name": "签字笔", "approved": False, "invoice_amount": 0,
         "materials": "已上传"},
        focus="核对申请单的信息是否完整")
    assert text == "申请物品：签字笔\n材料清单：已上传"


def test_prepare_attachments_reads_own_upload_docx_text(tmp_path, monkeypatch):
    scope = "mem-user-f434773f"
    (tmp_path / scope).mkdir()
    (tmp_path / scope / "申请单.docx.md").write_text(
        "采购申请：签字笔 100 支", encoding="utf-8")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(config, "user_scope", lambda username: scope)

    identity = usage.Identity(username="mem-user", role="user",
                              department="测试部", auth_source="local")
    items = orch._prepare_attachments(
        [f"uploads/{scope}/申请单.docx"], identity)

    assert len(items) == 1
    assert items[0]["name"] == "申请单.docx"
    assert items[0]["path"] == f"uploads/{scope}/申请单.docx"
    assert items[0]["text"] == "采购申请：签字笔 100 支"
    assert items[0]["truncated"] is False


def test_prepare_attachments_rejects_cross_scope_upload(tmp_path, monkeypatch):
    scope = "mem-user-f434773f"
    (tmp_path / "other-user").mkdir()
    (tmp_path / "other-user" / "secret.md").write_text("别人的材料",
                                                       encoding="utf-8")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(config, "user_scope", lambda username: scope)

    identity = usage.Identity(username="mem-user", role="user",
                              department="测试部", auth_source="local")
    assert orch._prepare_attachments(
        ["uploads/other-user/secret.md"], identity) == []


def test_prepare_attachments_accepts_scope_relative_name(tmp_path, monkeypatch):
    scope = "mem-user-f434773f"
    (tmp_path / scope).mkdir()
    (tmp_path / scope / "申请单.docx.md").write_text(
        "采购申请正文", encoding="utf-8")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(config, "user_scope", lambda username: scope)

    identity = usage.Identity(username="mem-user", role="user",
                              department="测试部", auth_source="local")
    for ref in (f"{scope}/申请单.docx.md", "申请单.docx"):
        items = orch._prepare_attachments([ref], identity)
        assert len(items) == 1
        assert items[0]["name"] == "申请单.docx"
        assert items[0]["text"] == "采购申请正文"


def test_prepare_attachments_maps_outputs_to_download_url():
    identity = usage.Identity(username="mem-user", role="user",
                              department="测试部", auth_source="local")
    items = orch._prepare_attachments(
        ["outputs/mem-user-f434773f/申请单.docx"], identity)
    assert items == [{
        "name": "申请单.docx",
        "path": "outputs/mem-user-f434773f/申请单.docx",
        "url": "/api/files/mem-user-f434773f/申请单.docx",
        "text": "",
        "chars": 0,
        "truncated": False,
    }]


def test_human_task_clips_attachments():
    attachments = [
        {"name": f"附件{i}.pdf", "path": f"uploads/scope/附件{i}.pdf",
         "text": "x" * (orch.ATTACHMENT_PREVIEW_CHARS + 20), "chars": 3020,
         "truncated": True}
        for i in range(12)
    ]
    task_id = orch.create_human_task(
        step_id="approve", role_id="manager", users=[_USERS[1]],
        inputs={}, session_id="s1", attachments=attachments)
    saved = orch.get_human_task(task_id)["attachments"]
    assert len(saved) == orch.MAX_TASK_ATTACHMENTS
    assert saved[0]["text"].startswith("x" * 100)
    assert "内容过长，已截断" in saved[0]["text"]
    assert saved[0]["truncated"] is True


def test_execute_reject_stops_workflow(monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: [_USERS[1]])
    monkeypatch.setattr(orch.custom_tools, "exec_mode", lambda: "local")
    monkeypatch.setattr(notifications, "create_workflow_task",
                        lambda **kwargs: 1)
    monkeypatch.setattr(orchestration_human_tasks, "_notify_workflow_done",
                        lambda *a, **k: None)
    monkeypatch.setattr(orch.STATE, "llm", object())

    definition = _human_definition()
    definition["steps"] = [definition["steps"][1]]
    definition["steps"][0].pop("inputs", None)

    async def _scenario():
        async def _act():
            for _ in range(30):
                await asyncio.sleep(0.05)
                with orch._HUMAN_TASKS_LOCK:
                    ids = [tid for tid, t in orch._HUMAN_TASKS.items()
                           if t["status"] == "pending"]
                if ids:
                    orch.complete_human_task(ids[0], "驳回：预算超标",
                                             decision="reject")
                    return

        actor = asyncio.create_task(_act())
        identity = usage.Identity(username="alice", role="user",
                                  department="采购部", auth_source="local")
        result = await orch.execute(definition, "采购 10 台显示器",
                                    identity=identity, session_id="")
        await actor
        return result

    result = asyncio.run(_scenario())
    assert result["ok"] is False
    assert "驳回" in result["error"]
    assert result["aborted"] is True


def test_maybe_handle_admin_can_process_others_task(monkeypatch):
    monkeypatch.setattr(notifications, "mark_task_read", lambda *a, **k: 1)
    task_id = orch.create_human_task(
        step_id="approve", role_id="manager", users=[_USERS[1]], inputs={},
        session_id="s1", step_description="审批采购申请",
        workflow_name="purchase-flow")
    reply = human_task_chat.maybe_handle("同意", "s1", "root", "admin")
    assert reply and "已记录你的处理结果（同意）" in reply
    task = orch.get_human_task(task_id)
    assert task["status"] == "completed"
    assert task["completed_by"] == "root"


def test_execute_falls_back_to_admin_when_mapping_empty(monkeypatch):
    users = _USERS + [{"username": "root", "role": "admin", "department": ""}]
    monkeypatch.setattr(auth_users, "list_users", lambda: users)
    monkeypatch.setattr(orch.custom_tools, "exec_mode", lambda: "local")
    monkeypatch.setattr(notifications, "create_workflow_task",
                        lambda **kwargs: 1)
    monkeypatch.setattr(orchestration_human_tasks, "_notify_workflow_done", lambda *a, **k: None)
    monkeypatch.setattr(orch.STATE, "llm", object())

    definition = _human_definition()
    definition["roles"][1]["user_mapping"] = [
        {"role": "approver", "department": "不存在的部门"}]
    definition["steps"] = [definition["steps"][1]]
    definition["steps"][0].pop("inputs", None)

    async def _scenario():
        async def _act():
            for _ in range(30):
                await asyncio.sleep(0.05)
                with orch._HUMAN_TASKS_LOCK:
                    pending = [(tid, t) for tid, t in orch._HUMAN_TASKS.items()
                               if t["status"] == "pending"]
                if pending:
                    task_id, task = pending[0]
                    assert [u["username"] for u in task["users"]] == ["root"]
                    orch.complete_human_task(task_id, "同意", decision="approve",
                                             completed_by="root")
                    return
            raise AssertionError("人工任务未创建")

        actor = asyncio.create_task(_act())
        identity = usage.Identity(username="alice", role="user",
                                  department="采购部", auth_source="local")
        result = await orch.execute(definition, "采购 10 台显示器",
                                    identity=identity, session_id="")
        await actor
        return result

    result = asyncio.run(_scenario())
    assert result["ok"] is True


@pytest.fixture
def _flow_state_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    monkeypatch.setattr(config, "STATE_DB", str(tmp_path / "state.db"))
    return tmp_path


def _flow_identity() -> usage.Identity:
    return usage.Identity(username="alice", role="user",
                          department="采购部", auth_source="local")


def test_instance_flow_tracks_nodes_and_visibility(_flow_state_db):
    definition = _human_definition()
    identity = _flow_identity()
    instance_id = orch.create_instance_row(
        definition, identity, {}, "hash-flow", session_id="s-flow",
        run_id="run-flow")
    assert instance_id

    orch.update_instance_step(instance_id, "apply", status="completed",
                              detail="已提交采购申请")
    orch.update_instance_step(instance_id, "approve", status="waiting",
                              assignees=["bob"])
    flow = orch.get_instance_flow(instance_id)
    assert flow["status"] == "running"
    assert flow["total_steps"] == 2
    assert flow["steps"][0]["status"] == "completed"
    assert flow["steps"][1]["status"] == "waiting"
    assert flow["steps"][1]["assignees"] == ["bob"]
    assert flow["current_step"]["step_id"] == "approve"

    assert orch.can_view_instance_flow(flow, "alice", "user")
    assert orch.can_view_instance_flow(flow, "bob", "approver")
    assert not orch.can_view_instance_flow(flow, "carol", "approver")
    assert orch.can_view_instance_flow(flow, "root", "admin")
    assert [f["instance_id"] for f in orch.list_instance_flows("alice")] \
        == [instance_id]
    assert orch.list_instance_flows("carol") == []


def test_instance_flow_rejection_keeps_later_steps_pending(_flow_state_db):
    definition = _human_definition()
    identity = _flow_identity()
    instance_id = orch.create_instance_row(
        definition, identity, {}, "hash-reject", session_id="s-reject")

    orch.update_instance_step(instance_id, "apply", status="completed",
                              detail="已提交")
    orch.update_instance_step(instance_id, "approve", status="rejected",
                              decision="reject", actor="bob",
                              detail="意见：预算超标")
    orch._finish_from_result({
        "ok": False, "aborted": True, "rejected": True,
        "failed_step": "approve",
        "error": "流程在步骤「approve」被驳回：意见：预算超标",
        "outputs": {}, "summary": "",
    }, instance_id)

    flow = orch.get_instance_flow(instance_id)
    assert flow["status"] == "rejected"
    assert flow["steps"][1]["status"] == "rejected"
    assert flow["steps"][1]["actor"] == "bob"
    assert flow["steps"][1]["decision"] == "reject"
    assert flow["current_step"]["step_id"] == "approve"


def test_execute_rejection_persists_step_state(_flow_state_db, monkeypatch):
    monkeypatch.setattr(auth_users, "list_users", lambda: _USERS)
    monkeypatch.setattr(orch.custom_tools, "exec_mode", lambda: "local")
    monkeypatch.setattr(notifications, "create_workflow_task",
                        lambda **kwargs: 1)
    monkeypatch.setattr(orchestration_human_tasks, "_notify_workflow_done", lambda *a, **k: None)
    monkeypatch.setattr(orch.STATE, "llm", object())

    definition = _human_definition()
    definition["steps"] = [definition["steps"][1]]
    definition["steps"][0].pop("inputs", None)
    identity = _flow_identity()
    instance_id = orch.create_instance_row(
        definition, identity, {}, "hash-exec-reject", session_id="s-exec")

    async def _scenario():
        async def _act():
            for _ in range(30):
                await asyncio.sleep(0.05)
                with orch._HUMAN_TASKS_LOCK:
                    pending = [tid for tid, t in orch._HUMAN_TASKS.items()
                               if t["status"] == "pending"]
                if pending:
                    assert orch.get_human_task(
                        pending[0])["instance_id"] == instance_id
                    orch.complete_human_task(
                        pending[0], "意见：预算超标", decision="reject",
                        completed_by="bob")
                    return
            raise AssertionError("人工任务未创建")

        actor = asyncio.create_task(_act())
        result = await orch.execute(
            definition, "采购申请", identity=identity, session_id="s-exec",
            instance_id=instance_id)
        await actor
        return result

    result = asyncio.run(_scenario())
    assert result["rejected"] is True
    flow = orch.get_instance_flow(instance_id)
    assert flow["steps"][0]["status"] == "rejected"
    assert flow["steps"][0]["actor"] == "bob"
    orch._finish_from_result(result, instance_id)
    assert orch.get_instance_flow(instance_id)["status"] == "rejected"


def test_flow_api_allows_participant_and_rejects_stranger(
        _flow_state_db, monkeypatch):
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    definition = _human_definition()
    instance_id = orch.create_instance_row(
        definition, _flow_identity(), {}, "hash-api", session_id="s-api")
    orch.update_instance_step(instance_id, "approve", status="waiting",
                              assignees=["bob"])

    def _request(username: str, role: str):
        return SimpleNamespace(
            state=SimpleNamespace(user={"username": username, "role": role}))

    data = asyncio.run(
        workflow_tasks.get_instance(instance_id, _request("bob", "approver")))
    assert data["instance_id"] == instance_id
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            workflow_tasks.get_instance(instance_id,
                                        _request("carol", "approver")))
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            workflow_tasks.get_instance("wfi-missing",
                                        _request("bob", "approver")))
    assert exc.value.status_code == 404

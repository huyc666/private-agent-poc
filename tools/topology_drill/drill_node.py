import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, "/workspace")
from server import config, db, sessions, tools_builtin, topology_guard  # noqa: E402
from server.state import STATE  # noqa: E402


def out(obj):
    print("DRILL_JSON:" + json.dumps(obj, ensure_ascii=False))


def q(sql, params=()):
    conn = db.connect("state")
    try:
        rows = db.execute(conn, sql, params).fetchall()
        conn.commit()
        return [dict(r) if hasattr(r, "keys") else list(r) for r in rows]
    finally:
        conn.close()


def q1(sql, params=()):
    r = q(sql, params)
    return list(r[0].values())[0] if r else None


async def setup_graph(turns):
    from server.agent import checkpointer as cp_mod, runtime
    from tools.eval_agent_tasks import _TurnState, _build_scripted_model_cls
    config.MOCK_LLM = False
    await cp_mod._make_checkpointer()
    cls = _build_scripted_model_cls()
    STATE.llm = cls(state_obj=_TurnState(turns))
    runtime._rebuild_graph()


async def main():
    cmd = sys.argv[1]
    if cmd == "precheck":
        assert topology_guard.check_topology(pg_max_connections=100)["ok"] is True
        out({"ok": True})

    elif cmd == "session_write":
        sessions.register_session("sess-cross-225", "eval-u1")
        sessions.append("sess-cross-225", "eval-u1", "user", "跨节点会话标记225")
        sessions.append("sess-cross-225", "eval-u1", "assistant", "收到跨节点标记")
        out({"ok": True, "count": len(sessions.history("sess-cross-225"))})

    elif cmd == "session_read":
        h = sessions.history("sess-cross-225")
        out({"ok": any("跨节点会话标记225" in (m.get("content") or "") for m in h), "count": len(h)})

    elif cmd == "file_write":
        p = Path(config.TOOL_WORKSPACE) / "outputs" / "drill_cross.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        data = "plan-22.5-shared-file".encode()
        p.write_bytes(data)
        out({"ok": True, "sha256": hashlib.sha256(data).hexdigest(), "rel": str(p.relative_to(config.TOOL_WORKSPACE))})

    elif cmd == "file_read":
        p = Path(config.TOOL_WORKSPACE) / "outputs" / "drill_cross.txt"
        data = p.read_bytes()
        out({"ok": hashlib.sha256(data).hexdigest() == sys.argv[2], "sha256": hashlib.sha256(data).hexdigest()})

    elif cmd == "approval_start":
        target = Path(config.TOOL_WORKSPACE) / "drill_delete_me.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("delete me cross node", encoding="utf-8")
        sessions.register_session("sess-appr-225", "eval-u1")
        await setup_graph([{"tool_calls": [{"name": "delete_workspace_file", "args": {"path": "drill_delete_me.txt"}}]},
                           {"content": "删除已完成"}])
        from server.agent.streaming import stream_reply
        evs = [ev async for ev in stream_reply(
            [{"role": "user", "content": "请删除 drill_delete_me.txt"}],
            session_id="sess-appr-225", user_id="eval-u1")]
        aids = [e.get("approval_id") for e in evs if e.get("type") == "approval_required"]
        out({"ok": bool(aids) and target.exists(), "aid": aids[0] if aids else "",
             "types": [e.get("type") for e in evs]})

    elif cmd == "approval_resume":
        from server import approval, approval_worker
        aid = sys.argv[2]
        turns = [{"content": "批准流程已完成"}]
        await setup_graph(turns)
        rc = approval.resolve(aid, True, username="eval-approver", role="admin")
        status = await approval_worker.resume_once(aid)
        row = q("SELECT status FROM approvals WHERE aid = ?", (aid,))
        target = Path(config.TOOL_WORKSPACE) / "drill_delete_me.txt"
        out({"ok": rc == "ok" and not target.exists() and row and row[0].get("status") in ("approved", "executed", "done"),
             "resolve": rc, "worker": status, "row": row, "file_exists": target.exists()})

    elif cmd == "kb_put":
        from tools import build_kb
        from tools.eval_kb_retrieval import fake_embed
        lib = Path(config.KB_HOME) / "eval_kb"
        lib.mkdir(parents=True, exist_ok=True)
        (lib / "travel.md").write_text("# 差旅制度\n差旅报销单据需在五个工作日内提交，超额需部门负责人审批。\n", encoding="utf-8")
        st = build_kb.build(lib, embed_fn=fake_embed)
        out({"ok": True, "stats": {k: v for k, v in st.items() if isinstance(v, (int, str, float))}})

    elif cmd == "kb_search":
        from server import kb_admin
        from tools.eval_kb_retrieval import fake_embed
        res = kb_admin.search_preview("eval_kb", "差旅报销 工作日", embed_fn=fake_embed, top_k=3)
        s = json.dumps(res, ensure_ascii=False)
        out({"ok": "travel.md" in s, "snippet": s[:300]})

    elif cmd == "sched_seed":
        now = time.time()
        q("DELETE FROM workflow_trigger_attempts WHERE schedule_id = 'sched-225-no-dup'")
        q("DELETE FROM workflow_schedules WHERE schedule_id = 'sched-225-no-dup'")
        q("INSERT INTO workflow_schedules (schedule_id, definition_name, params_json, interval_seconds,"
          " status, creator, creator_role, next_run, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
          ("sched-225-no-dup", "__nonexistent_def_225__", "{}", 3600, "active", "eval-u1", "user", now - 10, now))
        out({"ok": True})

    elif cmd == "sched_claim":
        from server.schedulers import claims
        jobs = claims.process_due(time.time())
        out({"ok": True, "jobs": len(jobs)})

    elif cmd == "sched_count":
        rows = q("SELECT COUNT(*) AS c FROM workflow_trigger_attempts WHERE schedule_id = 'sched-225-no-dup'")
        out({"count": int(list(rows[0].values())[0])})

    elif cmd == "insert_committed":
        n = int(sys.argv[2])
        q("CREATE TABLE IF NOT EXISTS drill_committed (id SERIAL PRIMARY KEY, tag TEXT)")
        for i in range(n):
            q("INSERT INTO drill_committed (tag) VALUES (?)", (f"commit-{i}",))
        out({"count": int(q("SELECT COUNT(*) AS c FROM drill_committed")[0]["c"])})

    elif cmd == "committed_count":
        out({"count": int(q("SELECT COUNT(*) AS c FROM drill_committed")[0]["c"])})

    elif cmd == "fail_closed_probe":
        mode = sys.argv[2]
        kw = {}
        if mode == "connection_budget_exceeded":
            kw["pg_max_connections"] = 20
        r = topology_guard.check_topology(**kw)
        failed_ids = sorted(c["id"] for c in r["checks"] if not c["ok"])
        out({"passed": (not r["ok"]) and (mode in failed_ids or mode == "connection_budget_exceeded" and "pg_connection_budget" in failed_ids or mode == "sqlite_multi_node" and "multi_node_pg_backends" in failed_ids or mode == "local_kb_path" and "shared_paths" in failed_ids or mode == "missing_shared_marker" and "shared_marker" in failed_ids or mode == "sandbox_token_configured" and "sandbox_token_configured" in failed_ids),
             "failed_checks": failed_ids})

    elif cmd == "sandbox_fail_closed":
        marker = Path(config.TOOL_WORKSPACE) / "sandbox_escape_marker.txt"
        marker.unlink(missing_ok=True)
        code = f"open({str(marker)!r}, 'w').write('escaped')"
        from server import tools_builtin
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            txt = ex.submit(tools_builtin.run_python_code, code).result(timeout=15)
        out({"passed": (not marker.exists()) and ("沙箱" in txt or "未启用" in txt or "失败" in txt), "msg": txt[:120]})

    elif cmd == "model_ping":
        from langchain_openai import ChatOpenAI
        try:
            llm = ChatOpenAI(model=os.environ.get("MODEL_NAME", "local-default"),
                             base_url=os.environ["LLM_BASE_URL"],
                             api_key=os.environ["LLM_API_KEY"],
                             timeout=4, max_retries=0)
            r = llm.invoke("ping")
            out({"ok": True, "content": str(r.content)})
        except Exception as e:
            out({"ok": False, "error": type(e).__name__})

    else:
        raise SystemExit(f"unknown cmd {cmd}")

asyncio.run(main())

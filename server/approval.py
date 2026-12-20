"""危险操作人工审批注册中心（DB 持久化版，P2 无状态化）。

存储：SQLite（STATE_DB，与会话记录同库），替代原进程内存 PENDING dict。
- 审批记录重启可查（审计列：状态 + 时间戳）；
- 同机多进程部署时，创建审批的 worker 与处理 /api/approve 的 worker 可以不同进程：
  决定落库，等待方轮询读取（0.4s 间隔，开销可忽略），跨进程协作成立。

状态机：pending → approved / rejected / expired / abandoned
- expired：超过 APPROVAL_TTL 仍未决议（fail-closed 语义等价于拒绝，但审计上可区分）；
- abandoned：approved 但后台执行明确失败且不会再有 worker 接手（v0.35.0 收窄口径，
  此前「approved 且未执行」即判 abandoned，异步化后这批记录正是待执行队列）。

执行连续性追踪（v0.17.2）：
- worker_id：创建审批的进程（hostname:pid），用于定位谁负责 resume；
- executed_at：Agent 把批准决议带进图并完成 resume 后标记。

审批异步化（v0.35.0）：
- resume_state 与 status 正交：(NULL) → resuming → done / failed；
- 批准后由后台 worker 认领（claim_for_resume 单条原子 UPDATE）并 resume 图，
  不再依赖发起请求的 SSE 连接存活；
- 失败不自动重试，置 failed 并写审计（危险操作重放的安全代价高于人工重发）。

安全原则不变：fail-closed —— 审批超时、记录丢失、审批服务异常，
一律视为拒绝，危险操作绝不执行。
"""
import asyncio
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import config, db, instance
from .usage import current_session, current_user

# 兼容常量：Mock 演示剧本与少量单测仍同步等待。异步化后生产路径不再用它，
# 真实等待上限由 config.APPROVAL_TTL 决定（见 wait_decision）。
APPROVAL_TIMEOUT = int(config.APPROVAL_RESUME_TIMEOUT)
POLL_INTERVAL = 0.4     # 等待方轮询数据库的间隔（跨进程协作的代价上限）

# 本进程标识（hostname:pid）：审批记录的创建者，即负责等待并 resume 图的 worker。
# 单节点 MemorySaver 下 resume 只能由创建它的进程完成（README 已声明），
# 该标识用于审计定位「批准了但没人执行」是哪台机哪个进程的责任。
WORKER_ID = instance.INSTANCE_ID
APPROVAL_RESUME_HEARTBEAT = instance.APPROVAL_RESUME_HEARTBEAT
APPROVAL_RESUME_LEASE_TTL = instance.APPROVAL_RESUME_LEASE_TTL

_lock = threading.Lock()

# 直接审批（v0.86 / PLAN 18.2）：不进入后台 resume 执行队列的审批类型，
# 批准时由决议动作在同一事务内完成状态变更（如共享知识库成员授予）。
RESUME_STATE_DIRECT = "direct"


def _db_path() -> Path:
    p = Path(config.STATE_DB)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _connect() -> sqlite3.Connection:
    """打开连接并设置同机多进程协作所需的 pragma：
    WAL 读写不互斥（同机多进程共享同一库文件的关键），busy_timeout 容忍短暂写锁竞争。"""
    return db.connect("state")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    if db.is_postgres(conn):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS approvals (
            aid TEXT PRIMARY KEY,
            tool TEXT NOT NULL,
            args TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created REAL NOT NULL,
            decided REAL
        )""")
    # v0.14.0 身份绑定迁移：旧库自动加列（旧记录为 NULL，
    # 其决议权限收紧为仅 approver/admin，见 resolve()）
    cols = {r[1] for r in conn.execute("PRAGMA table_info(approvals)")}
    for col in ("user_id", "session_id", "decided_by"):
        if col not in cols:
            conn.execute(f"ALTER TABLE approvals ADD COLUMN {col} TEXT")
    # v0.17.2 执行连续性迁移：worker_id = 创建审批的进程（审计定位）；
    # executed_at = Agent 完成 resume 的时间（approved 且为空 = 批准但未执行）。
    # 旧记录两列均为 NULL：approved 旧记录会在启动扫描时被标记 abandoned（无法追溯
    # 是否执行过，fail-closed 视为未执行），pending 旧记录照常 expired。
    for col in ("worker_id", "executed_at"):
        if col not in cols:
            conn.execute(f"ALTER TABLE approvals ADD COLUMN {col} TEXT")
    # v0.35.0 异步化迁移：resume_state 记录后台执行态（与 status 正交）。
    # 重新取一次列集合：上面两组循环复用同一个 cols，直接追加会漏列。
    cols = {r[1] for r in conn.execute("PRAGMA table_info(approvals)")}
    if "resume_state" not in cols:
        conn.execute("ALTER TABLE approvals ADD COLUMN resume_state TEXT")
    # resumed_at = worker 认领执行的时间（与「审批通过」的 decided 分开记）。
    # 悬挂收尾必须按认领时刻判断：一条一小时前批准的审批可能刚刚才被认领，
    # 用 decided 作基准会把正在跑的长任务误判为悬挂。
    # 必须用 REAL 而非 TEXT：TEXT 亲和性会把 time.time() 的浮点转成字符串，
    # 而 SQLite 里 REAL 与 TEXT 比较恒小于，`resumed_at <= ?` 会永远不成立。
    if "resumed_at" not in cols:
        conn.execute("ALTER TABLE approvals ADD COLUMN resumed_at REAL")
    if "resume_heartbeat" not in cols:
        conn.execute("ALTER TABLE approvals ADD COLUMN resume_heartbeat REAL")


def _execute(sql: str, params: tuple = ()) -> int:
    """执行写操作，返回受影响行数（在连接关闭前取 rowcount）。"""
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


def _query_one(sql: str, params: tuple = ()) -> dict | None:
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def create_approval(tool: str, args: dict) -> str:
    """登记一条待审批请求，返回 approval_id。
    创建人/来源会话取自请求上下文（contextvars，由 stream_reply 设置）；
    开放模式下为 anonymous / 空串。worker_id 记录创建进程（v0.17.2）。"""
    import json
    aid = uuid.uuid4().hex[:12]
    _execute(
        "INSERT INTO approvals (aid, tool, args, status, created, user_id, session_id, worker_id)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (aid, tool, json.dumps(args, ensure_ascii=False)[:2000], "pending",
         time.time(), current_user.get(), current_session.get(), WORKER_ID))
    return aid


def create_approval_fenced(session_id: str, generation: int,
                           tool: str, args: dict) -> str | None:
    """代际栅栏审批创建（v0.17.38 P0，spec 3.5）：单事务 BEGIN IMMEDIATE
    校验会话活跃且代际未变，通过才 INSERT——「校验 + 写入」与 mark_deleted
    写事务互斥，删除与审批创建竞争时不存在「删除完成后新增 pending」的
    中间态（复核报告 §5 验收 2）。会话已删/代际过期返回 None（fail-closed，
    调用方以 error 事件中止本轮，不等待不 resume）。
    归属列口径与 create_approval 一致（contextvars）。session_meta 表由
    sessions 模块维护；本事务内表尚不存在（理论边缘：审批先于任何 sessions
    调用）时按「无 meta 行 = 活跃代际 0」口径处理。"""
    import json
    aid = uuid.uuid4().hex[:12]
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            conn.isolation_level = None     # 手动事务：BEGIN IMMEDIATE 原子栅栏
            db.execute(conn, "BEGIN IMMEDIATE")
            try:
                if db.is_postgres(conn):
                    row = conn.execute(
                        "SELECT generation, deleted FROM session_meta"
                        " WHERE session_id = ? FOR UPDATE",
                        (session_id,)).fetchone()
                else:
                    row = conn.execute(
                        "SELECT generation, deleted FROM session_meta"
                        " WHERE session_id = ?",
                        (session_id,)).fetchone()
            except (RuntimeError, sqlite3.OperationalError):
                row = None   # session_meta 表尚未创建 = 无任何会话元数据
            ok = (row is None and generation == 0) or (
                row is not None and row[1] is None and row[0] == generation)
            if not ok:
                conn.rollback()
                return None
            conn.execute(
                "INSERT INTO approvals (aid, tool, args, status, created, user_id, session_id, worker_id)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (aid, tool, json.dumps(args, ensure_ascii=False)[:2000], "pending",
                 time.time(), current_user.get(), current_session.get(), WORKER_ID))
            conn.commit()
            return aid
        finally:
            conn.close()


def create_direct_approval(tool: str, args: dict, user_id: str,
                           session_id: str = "", conn=None) -> str | None:
    """登记一条「直接审批」（v0.86 / PLAN 18.2）：批准动作在决议事务内完成，
    不进入 approval_worker 的 resume 队列（resume_state='direct'）。

    user_id 为空返回 None（fail-closed，不写库）。
    conn 传入时复用调用方事务（不加 _lock、不提交、不关闭）；否则自行加锁提交。"""
    import json
    if not user_id:
        return None
    aid = uuid.uuid4().hex[:12]
    sql = ("INSERT INTO approvals (aid, tool, args, status, created, user_id,"
           " session_id, worker_id, resume_state)"
           " VALUES (?,?,?,?,?,?,?,?,?)")
    params = (aid, tool, json.dumps(args, ensure_ascii=False)[:2000], "pending",
              time.time(), user_id, session_id or "", WORKER_ID,
              RESUME_STATE_DIRECT)
    if conn is not None:
        db.execute(conn, sql, params)
        return aid
    with _lock:
        own = _connect()
        try:
            _ensure_schema(own)
            db.execute(own, sql, params)
            own.commit()
        except Exception:
            own.rollback()
            raise
        finally:
            own.close()
    return aid


async def wait_decision(aid: str, timeout: float | None = None):
    """等待用户审批决定。返回 True(批准) / False(拒绝) / None(超时或记录丢失)。

    轮询数据库而非进程内事件：审批决定可能由另一个 worker 进程写入。
    超时时把记录标记为 expired（仍 pending 才标记），保证迟到的决议不会
    产生「显示批准但实际未执行」的误导。

    timeout=None 取 config.APPROVAL_TTL（默认 7 天）。真实对话路径在 v0.35.0
    已改为「挂起即返回」，本函数只服务于 Mock 剧本、单测与同步回退路径。
    """
    if timeout is None:
        timeout = config.APPROVAL_TTL
    deadline = time.time() + timeout
    while True:
        rec = await asyncio.to_thread(
            _query_one, "SELECT status FROM approvals WHERE aid = ?", (aid,))
        if rec is None:
            return None
        if rec["status"] == "approved":
            return True
        if rec["status"] in ("rejected", "expired"):
            return False if rec["status"] == "rejected" else None
        if time.time() >= deadline:
            # 与 resolve 的竞态：只有成功把 pending 标成 expired 才算超时；
            # 落败说明决议已抢先落库，以决议为准（杜绝「显示批准但未执行」）
            n = await asyncio.to_thread(
                _execute,
                "UPDATE approvals SET status = 'expired', decided = ?"
                " WHERE aid = ? AND status = 'pending'",
                (time.time(), aid))
            if n == 0:
                rec = await asyncio.to_thread(
                    _query_one, "SELECT status FROM approvals WHERE aid = ?", (aid,))
                if rec and rec["status"] == "approved":
                    return True
                if rec and rec["status"] == "rejected":
                    return False
            return None
        await asyncio.sleep(POLL_INTERVAL)


def resolve(aid: str, approve: bool, username: str = "", role: str = "admin") -> str:
    """前端提交审批决定。返回 "ok" / "forbidden" / "not_found"（kb_* 另可能 "not_applicable"）。

    v0.86：共享知识库协作类审批（kb_*，见 kb_collab.KB_APPROVAL_TOOLS）转发到
    kb_collab.decide_kb_approval（负责人/受邀人/受让人专属决议 + 成员事务落库）；
    其余工具保持既有 admin/approver 决议路径不变。

    决议权限（v0.14.0，v0.17.9 收紧）：仅 admin / approver 可决议任何 pending。
    此前「普通 user 可决议自己创建的」存在自审自批漏洞——发起者自己批准即可
    放行危险操作（创建可执行工具、启停领域包等全局影响），审批门形同虚设。
    user 角色发起的审批等待 approver/admin 决议；开放模式调用方传 role="admin"。
    仅 pending → 决议 算成功（原子 UPDATE，并发重复提交安全）。
    """
    rec = _query_one(
        "SELECT status, user_id, tool, args, created FROM approvals WHERE aid = ?",
        (aid,))
    if rec is None or rec["status"] != "pending":
        return "not_found"
    from . import kb_collab
    if rec["tool"] in kb_collab.KB_APPROVAL_TOOLS:
        return kb_collab.decide_kb_approval(aid, approve, username, role)
    if role not in ("admin", "approver"):
        return "forbidden"
    # 职责分离（v0.17.41，spec 4.2）：发起者身份可判定（非 NULL、非 anonymous）
    # 且等于决议人 → 拒绝自审自批（发起者本人若为 admin/approver，此前可批准
    # 自己发起的审批，审批门形同虚设）。豁免面：开放模式（双方 anonymous）、
    # 存量 NULL user_id 记录、决议人身份为空——单决议人部署下该账号发起的
    # 审批将无人能批（fail-closed 方向），部署须保证至少两名决议角色（SECURITY.md）。
    initiator = rec["user_id"] or ""
    if (initiator and initiator != "anonymous" and username
            and username == initiator):
        return "forbidden"
    status = "approved" if approve else "rejected"
    n = _execute(
        "UPDATE approvals SET status = ?, decided = ?, decided_by = ?"
        " WHERE aid = ? AND status = 'pending'",
        (status, time.time(), username or None, aid))
    return "ok" if n > 0 else "not_found"


def decided_by_for(tool: str, args: dict) -> str:
    """按工具 + 审批参数查最近一次批准决议的决议人。

    4.3 global 确认留痕用：审批回调在发起者会话里执行，但真正确认的人是
    决议人；参数序列化口径与 create_approval 一致（截断 2000 字）。
    """
    import json
    rec = _query_one(
        "SELECT decided_by FROM approvals WHERE tool = ? AND args = ?"
        " AND status = 'approved' ORDER BY decided DESC LIMIT 1",
        (tool, json.dumps(args, ensure_ascii=False)[:2000]))
    return (rec or {}).get("decided_by") or ""


def pending_count() -> int:
    rec = _query_one(
        "SELECT COUNT(*) AS n FROM approvals WHERE status = 'pending'")
    return rec["n"] if rec else 0


def reject_pending_for_session(session_id: str) -> int:
    """会话删除编排调用（v0.17.37 P0-1）：该会话全部挂起审批 → rejected
    （decided_by='system'）——删除会话后其挂起的危险操作不得执行
    （fail-closed），等待方轮询读到 rejected 即中止。仅 pending 生效，
    幂等。返回标记条数。"""
    return _execute(
        "UPDATE approvals SET status = 'rejected', decided = ?, decided_by = 'system'"
        " WHERE session_id = ? AND status = 'pending'",
        (time.time(), session_id))


def mark_executed(aid: str) -> None:
    """Agent 已把批准决议带进图并完成 resume：标记 executed_at。
    仅对 approved 记录生效（幂等，重复调用无副作用）。
    未标记的 approved 记录 = 「批准了但没执行」，由 mark_abandoned 转为 abandoned。"""
    _execute(
        "UPDATE approvals SET executed_at = ? WHERE aid = ? AND status = 'approved'",
        (time.time(), aid))


def claim_for_resume(aid: str, now: float | None = None,
                     worker_id: str | None = None) -> bool:
    """后台 worker 认领一条待执行审批（v0.35.0）。

    单条原子 UPDATE：只有把 resume_state 从空置为 'resuming' 的那次调用返回
    True，多 worker / 多进程并发时天然互斥。认领失败即放弃（不排队重试）。
    """
    ts = time.time() if now is None else now
    n = _execute(
        "UPDATE approvals SET resume_state = 'resuming', worker_id = ?,"
        " resumed_at = ?, resume_heartbeat = ?"
        " WHERE aid = ? AND status = 'approved'"
        " AND (resume_state IS NULL OR resume_state = '')",
        (worker_id or WORKER_ID, ts, ts, aid))
    return n > 0


def renew_resume(aid: str, now: float | None = None,
                 worker_id: str | None = None) -> bool:
    """续约审批 resume 所有权；0 行表示已被接管/判死。"""
    ts = time.time() if now is None else now
    n = _execute(
        "UPDATE approvals SET resume_heartbeat = ?"
        " WHERE aid = ? AND status = 'approved'"
        " AND resume_state = 'resuming' AND worker_id = ?",
        (ts, aid, worker_id or WORKER_ID))
    return n > 0


def mark_resume_done(aid: str, worker_id: str | None = None) -> bool:
    """后台 resume 正常结束：done + executed_at（与 mark_executed 同口径）。"""
    now = time.time()
    n = _execute(
        "UPDATE approvals SET resume_state = 'done', executed_at = ?"
        " WHERE aid = ? AND resume_state = 'resuming' AND worker_id = ?",
        (now, aid, worker_id or WORKER_ID))
    return n > 0


def mark_resume_failed(aid: str, reason: str = "",
                       worker_id: str | None = None) -> bool:
    """后台 resume 失败（异常/超时）：终态 failed，绝不自动重试。

    reason 只进日志与审计，不落库——args 列已截断 2000 字，塞异常文本会污染展示。
    """
    n = _execute(
        "UPDATE approvals SET resume_state = 'failed'"
        " WHERE aid = ? AND resume_state = 'resuming' AND worker_id = ?",
        (aid, worker_id or WORKER_ID))
    return n > 0


def list_resumable(limit: int = 20) -> list[dict]:
    """待执行审批队列：已批准且尚未被认领，按决议时间升序（先批先执行）。"""
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            rows = conn.execute(
                "SELECT aid, tool, user_id, session_id, decided FROM approvals"
                " WHERE status = 'approved'"
                " AND (resume_state IS NULL OR resume_state = '')"
                " ORDER BY decided ASC, created ASC LIMIT ?",
                (max(1, int(limit)),)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def has_open_approval(session_id: str) -> bool:
    """本会话是否存在「未走完」的审批（v0.35.0 会话互斥）。

    会话处于 interrupt 挂起态时若再发新消息，LangGraph 会静默覆盖中断现场，
    原来那轮工作被丢弃。异步化把该窗口拉长到 APPROVAL_TTL，故必须拒绝。
    阻塞条件：pending，或 approved 且 resume_state 不在终态（NULL/''/resuming）。
    """
    rec = _query_one(
        "SELECT COUNT(*) AS n FROM approvals"
        " WHERE session_id = ?"
        " AND (status = 'pending'"
        "      OR (status = 'approved'"
        "          AND (resume_state IS NULL OR resume_state IN ('', 'resuming'))))",
        (session_id,))
    return bool(rec and rec["n"])


def reset_stale_resuming(grace: float, now: float | None = None,
                         dead_workers: set[str] | None = None) -> int:
    """收尾悬挂的 resuming（worker 进程崩溃留下的租约态）。

    改判 failed 而非重新入队：无法判断原 resume 是否已产生副作用，重放不安全。
    grace 应大于 APPROVAL_RESUME_TIMEOUT，避免误伤正在跑的长任务。
    计时基准是 resumed_at（认领时刻），不是 decided（审批通过时刻）。
    """
    ts = time.time() if now is None else now
    clauses = [
        "(resume_heartbeat IS NOT NULL AND resume_heartbeat <= ?)",
        "((worker_id IS NULL OR worker_id = '') AND resumed_at <= ?)",
        "(resume_heartbeat IS NULL AND resumed_at <= ?)",
    ]
    params: list[float | str] = [
        ts - instance.APPROVAL_RESUME_LEASE_TTL,
        ts - grace,
        ts - grace,
    ]
    dead = sorted(dead_workers or ())
    if dead:
        placeholders = ",".join("?" for _ in dead)
        clauses.insert(0, f"worker_id IN ({placeholders})")
        params = list(dead) + params
    return _execute(
        "UPDATE approvals SET resume_state = 'failed'"
        " WHERE status = 'approved' AND resume_state = 'resuming'"
        f" AND ({' OR '.join(clauses)})",
        tuple(params))


def requeue_failed(aid: str) -> bool:
    """把「后台执行失败」的审批重新放回待执行队列（v0.36.0 人工重试）。

    只允许 failed → 待执行，绝不自动调用：resume 可能已产生部分副作用
    （半途写文件、半途调外部 API），自动重放不安全，重试必须由人决定。
    必须同时清 resumed_at：reset_stale_resuming 以认领时刻判定悬挂，
    残留旧值会让下一次认领立刻被判成失败。
    """
    n = _execute(
        "UPDATE approvals SET resume_state = NULL, resumed_at = NULL,"
        " resume_heartbeat = NULL"
        " WHERE aid = ? AND status = 'approved' AND resume_state = 'failed'",
        (aid,))
    return n > 0


def mark_abandoned(grace: float = 0.0) -> int:
    """把「已批准但执行明确失败」的记录标记为 abandoned（审计可见执行丢失）。

    v0.35.0 口径收窄：异步化后「approved 且未执行」是**待执行队列**而非丢失，
    只有 resume_state='failed'（后台 worker 尝试过且失败，不会再有接手方）
    才转 abandoned。grace 保留为决议时间宽限，供多进程共享 STATE_DB 时使用。
    """
    return _execute(
        "UPDATE approvals SET status = 'abandoned', decided = ?"
        " WHERE status = 'approved' AND resume_state = 'failed'"
        " AND (decided IS NULL OR decided <= ?)",
        (time.time(), time.time() - grace))


def cleanup_stale(grace: float = 0.0) -> int:
    """服务启动时调用：
    1) 超过 APPROVAL_TTL + grace 仍 pending → expired；
    2) approved 且后台执行已失败（resume_state='failed'）→ abandoned。
    v0.35.0：pending 不再一律过期——审批人可能数天后才处理，TTL 由
    config.APPROVAL_TTL 决定；approved 未执行是待执行队列，交给 worker。
    """
    n = _execute(
        "UPDATE approvals SET status = 'expired', decided = ?"
        " WHERE status = 'pending' AND created <= ?",
        (time.time(), time.time() - (config.APPROVAL_TTL + grace)))
    return n + mark_abandoned(grace)


def list_recent(limit: int = 50, user_id: str = "") -> list[dict]:
    """最近审批记录（审计用）。user_id 非空时只返回该创建人的记录（资源级 ACL）。"""
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            cond = " WHERE user_id = ?" if user_id else ""
            params = (user_id, limit) if user_id else (limit,)
            rows = conn.execute(
                "SELECT aid, tool, args, status, created, decided,"
                " user_id, session_id, decided_by, worker_id, executed_at,"
                " resume_state"
                " FROM approvals"
                f"{cond} ORDER BY created DESC LIMIT ?", params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def require_approval(tool: str, args: dict, action: str, execute) -> str:
    """审批门：在 LangGraph 上下文中发起 interrupt 审批，用户批准后才调用 execute()。

    收敛所有「危险工具」的审批样板（原 7 处重复代码）：
    - tool: 工具名（展示在前端审批卡片）
    - args: 审批展示的参数摘要
    - action: 操作中文名（用于拒绝提示语，如 "删除"/"工具创建"）
    - execute: 零参数可调用对象，仅批准后执行

    fail-closed：不在图上下文 / 未配置 checkpointer / 用户拒绝 / 决定格式异常，
    一律不执行。interrupt 的中断信号（GraphBubbleUp）必须放行，不能吞掉。
    """
    try:
        from langgraph.types import interrupt

        decision = interrupt({"kind": "approval", "tool": tool, "args": args})
    except Exception as e:
        from langgraph.errors import GraphBubbleUp
        if isinstance(e, GraphBubbleUp):
            raise
        return "危险操作未执行：审批流不可用（fail-closed 安全策略）"
    if not isinstance(decision, dict) or not decision.get("approve"):
        return f"用户拒绝了该{action}操作，未执行。"
    return execute()

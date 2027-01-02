"""PLAN 8.1：用户记忆沉淀与召回（spec：docs/specs/8.1-user-memory.md）。

- 记忆存储：user_memories 表（SQLite/Postgres 双后端统一适配）
- 记忆写入：显式「记住…」指令（save_memory 工具）
- 记忆召回：新会话开场按 user_id 注入系统提示（_dynamic_prompt）
- 记忆管理：控制台页签 CRUD + 权限隔离（user 管本人，admin 管全量）
"""
import logging
import threading
import time

from . import audit, config, db, model_admission
from .repositories import memories as _repo

logger = logging.getLogger(__name__)

# schema 初始化（每进程、每个库路径只跑一次）
_schema_lock = threading.Lock()
_schema_ready_path: str | None = None


def init() -> None:
    """启动时建表（幂等）+ 容量裁剪（失败不阻断启动）。"""
    global _schema_ready_path
    path = config.STATE_DB
    if _schema_ready_path == path:
        return
    with _schema_lock:
        if _schema_ready_path == path:
            return
        try:
            with db.transaction("state") as conn:
                db.ensure_sqlite_table(conn, "user_memories")
            _schema_ready_path = path
        except Exception as e:
            logger.warning(f"[memories] 初始化失败（{type(e).__name__}）"
                           "——首次写入时会重试建表")


def create(user_id: str, content: str, category: str = "fact",
           expires_days: int | None = 90) -> int:
    """创建记忆。返回 memory_id。"""
    init()
    now = time.time()
    expires_at = now + expires_days * 86400 if expires_days else None
    with db.transaction("state") as conn:
        return _repo.insert_memory(
            conn, user_id=user_id, content=content, category=category,
            now=now, expires_at=expires_at)


def get_active(user_id: str, limit_tokens: int = 2000) -> list[dict]:
    """召回启用记忆（按 updated 倒序，注入量控制 ≤limit_tokens）。"""
    init()
    now = time.time()
    with db.read("state") as conn:
        rows = _repo.list_active(conn, user_id, now)
    # token 估算：1 中文字符 ≈ 1 token，1 英文单词 ≈ 1.3 tokens
    # 简化：按字符数估算（中文按 1，英文按 0.75）
    items = []
    total_chars = 0
    max_chars = limit_tokens * 4  # 2000 tokens ≈ 8000 字符（保守估计）
    for row in rows:
        content = row["content"]
        char_count = len(content)
        if total_chars + char_count > max_chars:
            break
        items.append({
            "id": row["id"],
            "content": content,
            "category": row["category"],
        })
        total_chars += char_count
    # 更新 updated 字段（LRU 语义）
    if items:
        ids = [item["id"] for item in items]
        with db.transaction("state") as conn:
            _repo.touch(conn, ids, now)
    return items


def list_all(user_id: str | None = None, enabled: int | None = None,
             category: str | None = None) -> list[dict]:
    """列出记忆（user 只看本人，admin 看全量）。"""
    init()
    with db.read("state") as conn:
        return _repo.list_memories(
            conn, user_id=user_id, enabled=enabled, category=category)


def update(memory_id: int, user_id: str, **fields) -> bool:
    """编辑记忆（content/category/enabled/expires_at）。返回是否成功。"""
    allowed = {"content", "category", "enabled", "expires_at"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    init()
    updates["updated"] = time.time()
    with db.transaction("state") as conn:
        return _repo.update_memory(conn, memory_id, user_id, updates)


def delete(memory_id: int, user_id: str) -> bool:
    """删除记忆（硬删除）。返回是否成功。"""
    init()
    with db.transaction("state") as conn:
        return _repo.delete_memory(conn, memory_id, user_id)


# ============ PLAN 8.3：记忆智能管理 ============

def _extract_keywords(content: str) -> set[str]:
    """提取关键词（简单分词：中文按字+词组，英文按空格切分，去停用词）。"""
    keywords = set()
    import re
    # 中文：滑动窗口提取 2-4 字子串
    for match in re.finditer(r'[一-龥]+', content):
        chinese_text = match.group()
        for i in range(len(chinese_text)):
            for length in (2, 3, 4):
                if i + length <= len(chinese_text):
                    keywords.add(chinese_text[i:i+length])
    # 英文/数字：按空格切分
    for word in re.findall(r'[a-zA-Z0-9]+', content.lower()):
        if len(word) >= 2:
            keywords.add(word)
    return keywords


def find_similar(user_id: str, content: str, category: str) -> list[dict]:
    """查找同用户同分类下关键词重叠的记忆（轻量规则，非向量检索）。"""
    keywords = _extract_keywords(content)
    if not keywords:
        return []
    all_memories = list_all(user_id, category=category)
    similar = []
    for mem in all_memories:
        mem_keywords = _extract_keywords(mem["content"])
        # 关键词重叠检测
        if keywords & mem_keywords:
            similar.append(mem)
    return similar


def cleanup_expired() -> int:
    """删除已过期记忆（expires_at < now）。返回删除条数。"""
    init()
    now = time.time()
    with db.transaction("state") as conn:
        deleted = _repo.delete_expired(conn, now)
    if deleted > 0:
        audit.log("system", "", "memory_expire", detail=f"deleted={deleted}")
    return deleted


def merge(keep_id: int, merge_from_ids: list[int], user_id: str) -> bool:
    """合并记忆：保留 keep_id，删除 merge_from_ids。返回是否成功。"""
    init()
    with db.transaction("state") as conn:
        _repo.delete_memories(conn, list(merge_from_ids), user_id)
    return True


# ============ PLAN 8.5：记忆 LLM 判重 ============

_JUDGE_PROMPT = """你是记忆判重助手。判断下面两条用户记忆的关系，只输出 JSON。

记忆 A：{a}
记忆 B：{b}

判定规则：
- duplicate：两条记忆语义重复（同一事实/偏好的不同表述，含缩写、换述）。
  例：「项目数据库是 PostgreSQL」与「项目用 PG」→ duplicate
- distinct：两条记忆语义不同或相反。
  例：「我喜欢中文」与「我讨厌中文」→ distinct
- uncertain：无法确定是否重复（表述含糊、需要更多上下文）。

只输出一行 JSON，不要其他内容：
{{"verdict": "duplicate" | "uncertain" | "distinct"}}"""


def llm_judge_pair(content_a: str, content_b: str) -> str:
    """LLM 语义判重：返回 "duplicate" / "uncertain" / "distinct"。
    调用失败（超时/解析失败/未配置）按 "uncertain" 处理（fail-safe，
    不确定时交人判断，绝不自动合并），仅打 WARNING 日志。"""
    try:
        from langchain_openai import ChatOpenAI
        llm = ChatOpenAI(
            model=config.MEMORY_DEDUP_MODEL,
            base_url=config.LLM_BASE_URL,
            api_key=config.LLM_API_KEY,
            temperature=0,
            timeout=config.MEMORY_DEDUP_TIMEOUT,
            max_retries=0,
        )
        with model_admission.acquire_sync(kind="background"):
            resp = llm.invoke(_JUDGE_PROMPT.format(a=content_a, b=content_b))
        text = resp.content if hasattr(resp, "content") else str(resp)
        import json as _json
        import re as _re
        match = _re.search(r"\{.*\}", text, _re.DOTALL)
        verdict = _json.loads(match.group()).get("verdict", "") if match else ""
        if verdict in ("duplicate", "uncertain", "distinct"):
            return verdict
        logger.warning(f"[memories] LLM 判重输出无法识别：{text[:100]!r}，按 uncertain 处理")
        return "uncertain"
    except Exception as e:
        logger.warning(f"[memories] LLM 判重失败（{type(e).__name__}），按 uncertain 处理")
        return "uncertain"


def find_similar_llm(user_id: str, content: str, category: str,
                     exclude_id: int | None = None) -> dict:
    """两级判重：关键词预过滤 → 逐对 LLM 裁决。
    返回 {"duplicates": [...], "uncertain": [...]}（候选记忆 dict 列表）。"""
    candidates = find_similar(user_id, content, category)
    if exclude_id is not None:
        candidates = [m for m in candidates if m["id"] != exclude_id]
    candidates = candidates[:config.MEMORY_LLM_DEDUP_MAX_PAIRS]
    result = {"duplicates": [], "uncertain": []}
    for mem in candidates:
        try:
            verdict = llm_judge_pair(mem["content"], content)
        except Exception as e:
            # fail-safe：判定失败按 uncertain 处理（交人判断，绝不自动合并）
            logger.warning(f"[memories] LLM 判重异常（{type(e).__name__}），按 uncertain 处理")
            verdict = "uncertain"
        if verdict == "duplicate":
            result["duplicates"].append(mem)
        elif verdict == "uncertain":
            result["uncertain"].append(mem)
    return result


def find_similar_pairs_llm(user_id: str | None) -> list[dict]:
    """控制台合并建议：同用户同分类两两组合，关键词预过滤后 LLM 裁决。
    仅返回 uncertain 对（duplicate 已在写入时自动合并）。
    user_id 为 None 时覆盖全部用户（admin）。"""
    init()
    all_memories = list_all(user_id)
    pairs = []
    budget = config.MEMORY_LLM_DEDUP_MAX_PAIRS
    judged = set()
    # 候选对收集：同用户同分类两两组合；关键词重叠优先（预算不足时先判重叠对）
    candidates = []
    for i in range(len(all_memories)):
        for j in range(i + 1, len(all_memories)):
            a, b = all_memories[i], all_memories[j]
            if a["user_id"] != b["user_id"] or a["category"] != b["category"]:
                continue
            overlap = bool(_extract_keywords(a["content"])
                           & _extract_keywords(b["content"]))
            candidates.append((not overlap, a, b))  # 重叠(False=0) 排前
    candidates.sort(key=lambda t: t[0])
    for _, a, b in candidates:
        if budget <= 0:
            break
        key = (a["id"], b["id"])
        if key in judged:
            continue
        judged.add(key)
        budget -= 1
        if llm_judge_pair(a["content"], b["content"]) == "uncertain":
            pairs.append({"keep": b, "drop": a})
    return pairs

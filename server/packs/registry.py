"""包启用状态：禁用名单持久化、启用判定与包列表。"""
import logging
import sqlite3
from .. import config, db
from . import store as _store
logger = logging.getLogger(__name__)
_disabled: set[str] = set()
_DISABLED_SCHEMA = '\nCREATE TABLE IF NOT EXISTS disabled_packs (\n    name TEXT PRIMARY KEY\n)\n'

def _disabled_db_connect() -> sqlite3.Connection:
    conn = db.connect('state')
    if db.is_postgres(conn):
        return conn
    conn.execute('PRAGMA journal_mode=WAL')
    return conn

def load_disabled_packs() -> None:
    """启动加载：从 STATE_DB 恢复禁用名单（重启不丢，Q2）。
    读失败保持空名单继续启动——fail-safe 方向：少禁用比多禁用安全，
    部署层仍可用 ENABLED_PACKS 兜底。"""
    try:
        conn = _disabled_db_connect()
        try:
            if not db.is_postgres(conn):
                conn.execute(_DISABLED_SCHEMA)
            rows = conn.execute('SELECT name FROM disabled_packs').fetchall()
        finally:
            conn.close()
        _disabled.clear()
        _disabled.update((r[0] for r in rows))
    except Exception as e:
        logger.warning(f'[packs] 禁用名单加载失败，按空名单继续（{type(e).__name__}）')

def _persist_disabled(name: str, disabled: bool) -> bool:
    """启停动作同步写库，返回是否成功。

    写库失败由调用方回滚内存态并向调用者报错（PLAN 3.2 评审②）：
    「运行时假成功 + 重启后静默复活」比「当场失败可重试」更危险——
    回滚后 disable 保持启用（可用性优先）、enable 保持停用（安全优先），
    两个方向都与部署层 ENABLED_PACKS 兜底语义自洽。"""
    try:
        conn = _disabled_db_connect()
        try:
            if not db.is_postgres(conn):
                conn.execute(_DISABLED_SCHEMA)
            if disabled:
                conn.execute('INSERT OR IGNORE INTO disabled_packs (name) VALUES (?)', (name,))
            else:
                conn.execute('DELETE FROM disabled_packs WHERE name = ?', (name,))
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception as e:
        logger.warning(f'[packs] 禁用名单写库失败（{type(e).__name__}），操作将回滚')
        return False

def _env_enabled(name: str) -> bool:
    raw = config.ENABLED_PACKS.strip()
    if not raw:
        return True
    return name in {x.strip() for x in raw.split(',') if x.strip()}

def is_enabled(pack) -> bool:
    """平台包始终启用（不受 ENABLED_PACKS 白名单与运行时禁用影响）；
    领域包受白名单与运行时禁用集合控制。兼容传入包名或 PackInfo。"""
    if isinstance(pack, dict):
        if pack.get('platform'):
            return pack['status'] == 'ok'
        name = pack['name']
    else:
        name = pack
    return _env_enabled(name) and name not in _disabled

def enabled_packs() -> list[dict]:
    """全部已启用且状态正常的包；平台包排最前（先加载，重名时领域包让路）。"""
    packs = [p for p in _store.scan_packs() if p['status'] == 'ok' and is_enabled(p)]
    return sorted(packs, key=lambda p: (not p['platform'], p['name']))

def list_packs() -> list[dict]:
    """管理视图：全部包及其状态（健康检查 / list_packs 工具用）。"""
    return [{'name': p['name'], 'version': p['version'], 'description': p['description'], 'status': p['status'], 'enabled': p['status'] == 'ok' and is_enabled(p), 'platform': p['platform'], 'error': p['error'], 'tools': [t.stem for t in p['tools']], 'skills': [s.name for s in p['skills']], 'env_keys': sorted(p.get('env', {}).keys()), 'trust': p.get('trust', 'unsigned'), 'permissions': p.get('permissions', []), 'allowed_roles': p.get('allowed_roles', []), 'allowed_departments': p.get('allowed_departments', []), 'knowledge_bases': p.get('knowledge_bases', []), 'requires_modules': p.get('requires_modules', []), 'dependency_mode': p.get('dependency_mode', '')} for p in _store.scan_packs()]

def _toggle_pack(name: str, *, enable: bool) -> tuple[str, str]:
    """启停核心。返回 (状态, 文案)，状态 ∈ ok / not_found / refused / error——
    调用方（HTTP 端点）按结构化状态分流，不再靠文案子串猜测（PLAN 3.2 评审①：
    此前文案含「不存在」的包名会被误路由 404 且漏审计）。
    校验顺序：存在性 → 平台包 → status（仅启用侧）→ ENABLED_PACKS → 写库。"""
    info = {p['name']: p for p in _store.scan_packs()}.get(name)
    if info is None:
        return ('not_found', f'领域包「{name}」不存在')
    if info['platform']:
        if enable:
            return ('refused', f'「{name}」是平台包，始终处于启用状态，无需操作。')
        return ('refused', f'「{name}」是平台包（跨领域通用基础能力），运行时不可禁用；如确需下线，请管理员在部署层移除 packs/ 下对应目录。')
    if enable:
        if info['status'] != 'ok':
            return ('refused', f"领域包「{name}」不可启用：{info['error']}")
        if not _env_enabled(name):
            return ('refused', f'领域包「{name}」被 ENABLED_PACKS 环境变量排除，请先调整配置')
        _disabled.discard(name)
        if not _persist_disabled(name, False):
            _disabled.add(name)
            return ('error', f'领域包「{name}」启用未生效（停用名单写库失败），请稍后重试')
        return ('ok', f'领域包「{name}」已启用：其工具/技能/提示词已挂载到 Agent，停用名单已同步清除。')
    if not _env_enabled(name):
        return ('refused', f'领域包「{name}」已被 ENABLED_PACKS 环境变量排除，无需禁用')
    _disabled.add(name)
    if not _persist_disabled(name, True):
        _disabled.discard(name)
        return ('error', f'领域包「{name}」停用未生效（停用名单写库失败），请稍后重试')
    return ('ok', f'领域包「{name}」已禁用（立即生效）：其工具/技能/提示词已从 Agent 移除，停用名单已持久化（重启不丢）。')

def disable_pack(name: str) -> str:
    """运行时禁用（立即生效并持久化）。Agent 工具入口，返回结果文案。"""
    return _toggle_pack(name, enable=False)[1]

def enable_pack(name: str) -> str:
    """运行时启用。Agent 工具入口，返回结果文案。"""
    return _toggle_pack(name, enable=True)[1]

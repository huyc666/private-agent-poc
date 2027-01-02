"""知识库管理：常量、异常、库名校验与目录/锁辅助（24.5 自 kb_admin.py 拆分）。"""
from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

from server import config
from tools import build_kb

logger = logging.getLogger("server.kb_admin")


KB_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


DOC_EXTS = tuple(build_kb.PARSE_EXTS)


MAX_DOC_NAME = 120


_WIN_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')


_WIN_RESERVED = {"con", "prn", "aux", "nul",
                 *(f"com{i}" for i in range(1, 10)),
                 *(f"lpt{i}" for i in range(1, 10))}


RESERVED_NAMES = {"kb.db", "kb.db.bak", "kb.db.tmp", "kb.lock", "doc_acl.json"}


VALID_ROLES = ("user", "approver", "admin")


SCOPE_KEYS = ("knowledge_bases", "allowed_roles", "allowed_departments")


_SEARCH_TOPN = 20      # 每通道参与 RRF 融合的条数（与包内检索工具同口径）


_RRF_K = 60            # RRF 平滑常数


_SNIPPET_MAX = 400


MAX_IMPORT_ENTRIES = 500


MAX_IMPORT_BYTES = 200 * 1024 * 1024


_UNSET = object()      # search_preview 的 embed_fn 缺省哨兵


_REBUILD_LOCKS: dict[str, threading.Lock] = {}


_REBUILD_LOCKS_GUARD = threading.Lock()


class KbAdminError(ValueError):
    """校验失败（路由映射 400）。"""


def kb_home() -> Path:
    """知识库根目录（测试经 config.KB_HOME monkeypatch 注入）。"""
    return config.KB_HOME


def valid_kb_name(name: str) -> bool:
    return bool(KB_NAME_RE.match(name or ""))


def safe_doc_name(raw: str) -> str:
    """校验并归一化知识库文档名；非法抛 KbAdminError。"""
    name = (raw or "").strip()
    if not name:
        raise KbAdminError("文档名不能为空")
    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or name in (".", "..") or name.startswith("."):
        raise KbAdminError("非法文档名")
    if len(name) > MAX_DOC_NAME:
        raise KbAdminError(f"文档名过长（上限 {MAX_DOC_NAME} 字）")
    if _WIN_BAD_NAME.search(name) or name.endswith("."):
        raise KbAdminError("文档名含非法字符")
    if name.split(".", 1)[0].lower() in _WIN_RESERVED:
        raise KbAdminError("文档名是系统保留名")
    if name.lower() in RESERVED_NAMES:
        raise KbAdminError("文档名与索引文件冲突")
    suffix = Path(name).suffix.lower()
    if suffix not in DOC_EXTS:
        raise KbAdminError(
            f"不支持的文档格式（支持：{'/'.join(DOC_EXTS)}）")
    return name


def _library_dir(name: str) -> Path | None:
    if not valid_kb_name(name):
        return None
    target = kb_home() / name
    return target if target.is_dir() else None


def _lock_for(name: str) -> threading.Lock:
    with _REBUILD_LOCKS_GUARD:
        lock = _REBUILD_LOCKS.get(name)
        if lock is None:
            lock = threading.Lock()
            _REBUILD_LOCKS[name] = lock
        return lock

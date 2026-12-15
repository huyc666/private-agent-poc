"""草稿仓：读写、TTL 清理、列表。"""
import json
import re
import time
from pathlib import Path
from .. import config
DRAFT_ID_PATTERN = re.compile('^pkd-[a-f0-9]{16}$')

def _drafts_dir() -> Path:
    d = Path(config.PACK_DRAFTS_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d

def _draft_path(draft_id: str) -> Path | None:
    if not DRAFT_ID_PATTERN.match(draft_id or ''):
        return None
    return _drafts_dir() / f'{draft_id}.json'

def _load_draft(draft_id: str) -> dict | None:
    from . import gaps as _gaps
    p = _draft_path(draft_id)
    if p is None or not p.is_file():
        return None
    try:
        draft = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(draft, dict):
        _gaps._ensure_gap_items(draft)
    return draft

def _save_draft(draft: dict) -> None:
    p = _drafts_dir() / f"{draft['draft_id']}.json"
    tmp = p.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(draft, ensure_ascii=False, indent=1), encoding='utf-8')
    import os
    os.replace(tmp, p)

def _drop_source_snapshot(draft: dict) -> None:
    """确认/放弃后不再保留源文档全文快照。"""
    src = draft.get('source')
    if isinstance(src, dict):
        src.pop('doc_norm', None)

def _pending_count() -> int:
    n = 0
    for p in _drafts_dir().glob('pkd-*.json'):
        try:
            if json.loads(p.read_text(encoding='utf-8')).get('status') == 'pending':
                n += 1
        except (OSError, json.JSONDecodeError):
            continue
    return n

def cleanup_expired_drafts(now: float | None=None) -> int:
    """删除超过 TTL 的 pending 草稿（AC1）；confirmed/discarded 留作审计。"""
    if config.PACK_DRAFT_TTL_DAYS <= 0:
        return 0
    cutoff = (time.time() if now is None else now) - config.PACK_DRAFT_TTL_DAYS * 86400
    removed = 0
    for p in _drafts_dir().glob('pkd-*.json'):
        try:
            d = json.loads(p.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            continue
        if d.get('status') != 'pending':
            continue
        try:
            created = float(d.get('created_ts') or 0)
        except (TypeError, ValueError):
            created = 0
        if created and created < cutoff:
            try:
                p.unlink()
                removed += 1
            except OSError:
                continue
    return removed

def list_drafts() -> list[dict]:
    """全部草稿元信息（不含 spec 正文），按创建时间倒序。"""
    from . import gaps as _gaps
    cleanup_expired_drafts()
    out = []
    for p in _drafts_dir().glob('pkd-*.json'):
        try:
            d = json.loads(p.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(d, dict):
            continue
        _gaps._ensure_gap_items(d)
        out.append({k: d.get(k) for k in ('draft_id', 'name', 'description', 'status', 'created_ts', 'created_by', 'gaps', 'gap_items', 'update_of', 'metrics')})
    out.sort(key=lambda d: d.get('created_ts') or 0, reverse=True)
    return out

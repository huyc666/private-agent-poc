"""知识库管理：ZIP 批量导入（24.5 自 kb_admin.py 拆分）。"""
from __future__ import annotations

import io
import logging
import stat
import zipfile
from pathlib import Path

from server import file_assets
from server.kb_admin.common import (
    DOC_EXTS, MAX_IMPORT_BYTES, MAX_IMPORT_ENTRIES, KbAdminError, _library_dir,
    safe_doc_name)

logger = logging.getLogger("server.kb_admin")


def _zip_entry_name(info: zipfile.ZipInfo) -> str:
    """取 zip 条目的相对路径（反斜杠归一化），并拒绝符号链接条目。"""
    mode = (info.external_attr >> 16) & 0o170000
    if stat.S_ISLNK(mode):
        raise KbAdminError(f"压缩包含符号链接条目：{info.filename}")
    return info.filename.replace("\\", "/").strip("/")


def _import_rel_name(raw: str) -> str:
    """把 zip 内路径压成单层文档名；超过一层子目录视为不合法。"""
    parts = [p for p in raw.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise KbAdminError(f"压缩包含路径穿越条目：{raw}")
    if not parts:
        raise KbAdminError(f"压缩包含空路径条目：{raw}")
    if len(parts) > 2:
        raise KbAdminError(f"压缩包目录层级过深（最多一层子目录）：{raw}")
    return parts[-1]


def import_zip(name: str, filename: str, data: bytes, *,
               overwrite: bool = False) -> dict:
    """把 zip 内的文档批量导入知识库（不触发重建，由路由层统一重建）。

    安全约束：条目数 ≤ MAX_IMPORT_ENTRIES、解压总量 ≤ MAX_IMPORT_BYTES、
    拒绝符号链接与 ``..``、只接受单层子目录、只导入 DOC_EXTS 后缀。
    返回 imported / skipped / conflicts 三张清单，便于前端逐条说明。
    """
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    if not data:
        raise KbAdminError("压缩包内容为空")
    if len(data) > MAX_IMPORT_BYTES:
        raise KbAdminError(
            f"压缩包超过上限（{MAX_IMPORT_BYTES // (1024 * 1024)}MB）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise KbAdminError("不是有效的 zip 压缩包") from exc

    imported: list[dict] = []
    skipped: list[dict] = []
    conflicts: list[dict] = []
    seen: dict[str, str] = {}
    total_bytes = 0
    try:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_IMPORT_ENTRIES:
            raise KbAdminError(
                f"压缩包条目过多（{len(infos)} > {MAX_IMPORT_ENTRIES}）")
        for info in infos:
            raw = _zip_entry_name(info)
            if not raw:
                continue
            base = raw.rsplit("/", 1)[-1]
            if base.startswith(".") or "__MACOSX" in raw or base.lower() in (
                    "thumbs.db", "desktop.ini"):
                skipped.append({"name": raw, "reason": "系统/隐藏文件"})
                continue
            doc_name = _import_rel_name(raw)
            if Path(doc_name).suffix.lower() not in DOC_EXTS:
                skipped.append({"name": raw, "reason": "不支持的文件类型"})
                continue
            try:
                safe = safe_doc_name(doc_name)
            except KbAdminError as exc:
                skipped.append({"name": raw, "reason": str(exc)})
                continue
            if safe in seen:
                skipped.append({"name": raw,
                                "reason": f"包内重名（已按 {seen[safe]} 处理）"})
                continue
            total_bytes += info.file_size
            if total_bytes > MAX_IMPORT_BYTES:
                raise KbAdminError(
                    f"解压后总量超过上限（{MAX_IMPORT_BYTES // (1024 * 1024)}MB）")
            target = lib_dir / safe
            if target.exists() and not overwrite:
                conflicts.append({"name": safe, "reason": "同名文档已存在"})
                continue
            with zf.open(info) as src:
                payload = src.read(MAX_IMPORT_BYTES + 1)
            if len(payload) > MAX_IMPORT_BYTES:
                raise KbAdminError(f"条目解压后超过上限：{raw}")
            try:
                file_assets.atomic_write_bytes(target, payload)
            except OSError as exc:
                raise KbAdminError("文档写入失败（检查知识库目录权限）") from exc
            seen[safe] = raw
            imported.append({"name": safe, "bytes": len(payload), "source": raw})
    finally:
        zf.close()
    if not imported:
        reason = "压缩包内没有可导入的文档"
        if conflicts:
            reason = "压缩包内文档全部同名（勾选覆盖后可重试）"
        raise KbAdminError(reason)
    return {"kb": name, "zip": filename or "", "imported": imported,
            "skipped": skipped, "conflicts": conflicts,
            "bytes": sum(i["bytes"] for i in imported)}

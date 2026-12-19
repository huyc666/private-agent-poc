"""共享文件资产寻址（v0.64）。

上传、产出与知识库目录可由 NFSv4.1+/SMB3 挂载目录承载。业务层继续使用
``uploads/...``、``outputs/...``、``kb/...`` 逻辑路径；本模块负责：

* 逻辑路径 → 物理路径的边界校验（拒绝绝对路径、控制字符与目录穿越）；
* 共享根可用性检查，避免把“未挂载”误当成“空目录”；
* 同目录临时文件 + ``os.replace`` 原子写入。

对外错误只暴露 ``共享存储不可用``，不携带物理路径或底层 OSError 文本。
"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Dict

from . import config

ASSET_PREFIXES = ("uploads", "outputs", "kb")

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class AssetPathError(ValueError):
    """逻辑路径非法（调用方应返回 400，而非存储不可用 503）。"""


class AssetStorageError(RuntimeError):
    """共享存储不可用或原子写入失败。消息固定，不包含物理路径。"""

    def __init__(self, root: str = ""):
        self.root = root
        super().__init__("共享存储不可用")


def _root_attr(prefix: str) -> str:
    if prefix == "uploads":
        return "UPLOADS_DIR"
    if prefix == "outputs":
        return "OUTPUTS_DIR"
    if prefix == "kb":
        return "KB_HOME"
    raise AssetPathError("unknown asset prefix")


def root_for(prefix: str) -> Path:
    if prefix not in ASSET_PREFIXES:
        raise AssetPathError("unknown asset prefix")
    return Path(getattr(config, _root_attr(prefix))).expanduser().resolve()


def is_under_workspace(path: Path | str) -> bool:
    """目录是否位于本机工作区内（决定是否允许启动时自动迁移）。"""
    try:
        return Path(path).expanduser().resolve().is_relative_to(
            config.TOOL_WORKSPACE.resolve())
    except (OSError, ValueError):
        return False


def _split_logical(logical: str) -> tuple[str, list[str]]:
    if not isinstance(logical, str):
        raise AssetPathError("logical path must be text")
    value = logical.strip().replace("\\", "/")
    if not value or _CONTROL_RE.search(value):
        raise AssetPathError("invalid logical path")
    if value.startswith("/") or _DRIVE_RE.match(value):
        raise AssetPathError("absolute path rejected")
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise AssetPathError("invalid logical path segment")
    prefix = parts[0]
    if prefix not in ASSET_PREFIXES or len(parts) < 2:
        raise AssetPathError("unknown asset prefix")
    return prefix, parts[1:]


def _ensure_root(prefix: str, *, for_write: bool) -> Path:
    root = root_for(prefix)
    if not root.is_dir():
        # 本地默认目录可在首次写入时创建；外部共享根缺失必须 fail-closed，
        # 否则未挂载的 NFS/SMB 会被静默当成空目录并写入本机磁盘。
        if for_write and is_under_workspace(root):
            try:
                root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise AssetStorageError(prefix) from exc
        elif for_write:
            raise AssetStorageError(prefix)
        elif not is_under_workspace(root):
            raise AssetStorageError(prefix)
        else:
            return root
    if not os.access(root, os.R_OK):
        raise AssetStorageError(prefix)
    if for_write and prefix in ("uploads", "outputs", "kb") and not os.access(root, os.W_OK):
        raise AssetStorageError(prefix)
    return root


def logical_to_physical(logical: str, *, for_write: bool = False) -> Path:
    """把逻辑资产路径解析为共享根内的物理路径并校验边界。"""
    prefix, rest = _split_logical(logical)
    root = _ensure_root(prefix, for_write=for_write)
    target = root.joinpath(*rest)
    try:
        resolved = target.resolve(strict=False)
        if not resolved.is_relative_to(root):
            raise AssetPathError("path escapes asset root")
        if for_write:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            # mkdir 后再校验一次，防符号链接/竞态把父目录带出共享根。
            resolved = target.resolve(strict=False)
            if not resolved.is_relative_to(root):
                raise AssetPathError("path escapes asset root")
    except AssetPathError:
        raise
    except OSError as exc:
        raise AssetStorageError(prefix) from exc
    return resolved


def accessible_root(prefix: str, *, for_write: bool = False) -> Path:
    """返回已校验可用性的资产根（供清单遍历使用）。"""
    return _ensure_root(prefix, for_write=for_write)


def ensure_local_roots() -> None:
    """启动时创建本地默认资产根；外部共享根不自动创建。"""
    for prefix in ASSET_PREFIXES:
        root = root_for(prefix)
        if root.is_dir() or not is_under_workspace(root):
            continue
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError:
            # 启动不因本地目录失败而中断；业务请求会返回 503。
            continue


def _root_status(prefix: str) -> str:
    root = root_for(prefix)
    if not root.is_dir():
        return "missing"
    if not os.access(root, os.R_OK):
        return "unreadable"
    if prefix in ("uploads", "outputs") and not os.access(root, os.W_OK):
        return "unwritable"
    return "ok"


def check_roots() -> Dict[str, str]:
    """逐资产根返回 ``ok`` / ``missing`` / ``unreadable`` / ``unwritable``。"""
    return {prefix: _root_status(prefix) for prefix in ASSET_PREFIXES}


def unavailable_http_body() -> dict:
    return {"error": "共享存储不可用"}


def _atomic_write(target: Path, writer) -> None:
    tmp = target.with_name(
        f".{target.name}.pap-tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        writer(tmp)
        os.replace(tmp, target)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise AssetStorageError() from exc
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(path: Path | str, text: str) -> None:
    target = Path(path)

    def _write(tmp: Path) -> None:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())

    _atomic_write(target, _write)


def atomic_write_bytes(path: Path | str, data: bytes) -> None:
    target = Path(path)

    def _write(tmp: Path) -> None:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())

    _atomic_write(target, _write)

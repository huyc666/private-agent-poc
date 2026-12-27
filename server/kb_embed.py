"""本地嵌入模型加载保护（v0.93，PLAN P19.5）。

纯标准库、无 server/tools 依赖；fastembed 仅在子线程内惰性导入。
宿主与领域包工具共用同一口径：本地文件优先、短超时、失败快返回。
"""
from __future__ import annotations

import os
import threading
import importlib

DEFAULT_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_LOAD_TIMEOUT = 10.0
_FALSY = {"0", "false", "no", "off"}


class EmbedUnavailable(RuntimeError):
    """本地嵌入模型缺失或加载失败。"""


class EmbedLoadTimeout(EmbedUnavailable):
    """本地嵌入模型加载超过约定超时。"""


def embed_load_timeout() -> float:
    raw = (os.environ.get("EMBED_LOAD_TIMEOUT") or "").strip()
    if not raw:
        return DEFAULT_LOAD_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_LOAD_TIMEOUT
    if value <= 0:
        return DEFAULT_LOAD_TIMEOUT
    return value


def embed_local_files_only() -> bool:
    raw = (os.environ.get("EMBED_LOCAL_FILES_ONLY") or "1").strip().lower()
    return raw not in _FALSY


def describe_error(exc: BaseException) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    return msg[:200]


def load_text_embedding(model_name: str, cache_dir: str | None,
                        timeout: float | None = None):
    limit = embed_load_timeout() if timeout is None else float(timeout)
    box: dict[str, object] = {}
    done = threading.Event()

    def _load() -> None:
        try:
            TextEmbedding = importlib.import_module("fastembed").TextEmbedding
            box["engine"] = TextEmbedding(
                model_name=model_name, cache_dir=cache_dir,
                local_files_only=embed_local_files_only())
        except BaseException as exc:  # noqa: BLE001 - 统一包装为本地不可用
            box["error"] = exc
        finally:
            done.set()

    worker = threading.Thread(target=_load, name="kb-embed-load", daemon=True)
    worker.start()
    if not done.wait(limit):
        raise EmbedLoadTimeout(
            f"本地嵌入模型加载超时（>{limit:g}s，{model_name}）")
    error = box.get("error")
    if error is not None:
        raise EmbedUnavailable(
            f"本地嵌入模型不可用（{model_name}，{describe_error(error)}）"
        ) from error
    engine = box.get("engine")
    if engine is None:
        raise EmbedUnavailable(f"本地嵌入模型不可用（{model_name}，返回空引擎）")
    return engine


def reset_cache() -> None:
    """共享层不保存引擎/失败缓存；调用方模块自行清理，保留统一入口。"""


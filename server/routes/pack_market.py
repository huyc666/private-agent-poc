"""包市场索引端点（7.3，只读）：GET /api/pack-market/index 与
GET /api/pack-market/files/{filename}。任何已认证身份可读索引与下载
（下载本身不构成能力变更，安装才构成）；全程 asyncio.to_thread 不阻塞
事件循环。spec: docs/specs/7.3-pack-market.md v2 §2.3。
"""
import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from server import audit, auth, config, pack_market
from server.webdeps import _acl_identity

logger = logging.getLogger(__name__)

router = APIRouter()


def _unauthorized() -> JSONResponse:
    return JSONResponse({"error": "未登录"}, status_code=401)


@router.get("/api/pack-market/index")
async def pack_market_index(request: Request):
    """返回内置索引目录的合规条目列表。远端索引不走此端点——端点只服务
    内置索引目录（远端由安装工具消费侧按 spec 2.4 选源，fail-closed）。
    索引读取不记审计（只读元数据）。"""
    if auth.enabled():
        ident = _acl_identity(request)
        if not ident:
            return _unauthorized()
    packages = await asyncio.to_thread(pack_market.scan_index)
    return {"packages": packages}


@router.get("/api/pack-market/files/{filename}")
async def pack_market_file(request: Request, filename: str):
    """下载索引目录内 zip。文件名基名白名单校验（防路径穿越）。"""
    if auth.enabled():
        ident = _acl_identity(request)
        if not ident:
            return _unauthorized()
    if not pack_market._ZIP_FILENAME_PATTERN.match(filename):
        return JSONResponse({"error": "文件名不合规"}, status_code=400)
    idx_dir = Path(config.PACK_MARKET_INDEX_DIR)
    zpath = idx_dir / filename
    if not zpath.is_file():
        return JSONResponse({"error": "文件不存在"}, status_code=404)
    return FileResponse(str(zpath), filename=filename)

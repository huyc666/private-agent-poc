"""领域包只读清单（v0.48.1 AC2）：控制台不再依赖 /api/health 的 packs 字段。"""
from fastapi import APIRouter

from server import packs

router = APIRouter()


@router.get("/api/packs")
def list_packs() -> dict:
    return {"packs": packs.list_packs()}

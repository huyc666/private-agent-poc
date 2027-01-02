"""启动阶段 13–14：企业连接器清单日志与沙箱镜像自动构建（异常仅告警）。"""
from __future__ import annotations

import asyncio
import logging

from server import config, connectors

logger = logging.getLogger("server.main")


async def start_connectors() -> None:
    if not config.CONNECTORS_ENABLED:
        return
    try:
        conns = await asyncio.to_thread(connectors.list_connectors)
        active = [c["name"] for c in conns if c["enabled"]]
        if active:
            logger.info(f"[connectors] 已启用企业连接器：{'、'.join(active)}")
        else:
            logger.info("[connectors] 未启用任何企业连接器（CONNECTORS_DIR="
                        f"{config.CONNECTORS_DIR}）")
        for c in conns:
            if c["enabled"] and c.get("inbound"):
                logger.warning(
                    f"[connectors] 「{c['name']}」入站端点已开放："
                    f"/api/connectors/inbound/{c['name']}"
                    "（HMAC 验签，密钥取自环境变量）")
    except Exception as e:
        logger.warning(f"[connectors] 连接器列表加载失败（忽略）: {e}")


async def start_sandbox() -> None:
    # PLAN 7.4：沙箱镜像自动构建。默认不自动构建（构建会拉 pip 依赖并重建
    # 容器，属部署动作）；开启后启动即按包依赖重建，保证「声明依赖即可用」。
    if not (config.SANDBOX_AUTO_BUILD and config.SANDBOX_URL):
        return
    try:
        from server import sandbox_build
        built = await asyncio.to_thread(sandbox_build.build_image, False, True)
        if built.get("status") == "ok":
            logger.info(f"[sandbox] {built.get('message', '镜像已重建')}")
        else:
            logger.warning("[sandbox] 自动构建失败（fail-closed，包依赖可能不可用）："
                           f"{built.get('message', '')}")
    except Exception as e:
        logger.warning(f"[sandbox] 自动构建异常（忽略）: {e}")

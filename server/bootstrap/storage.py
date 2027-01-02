"""启动阶段 5–11：认证引导、审计/记忆/包禁用名单/文件根与两次目录迁移。"""
from __future__ import annotations

import asyncio

from server import audit, auth, file_assets, memories, packs
from server.bootstrap.migrations import _migrate_legacy_file_dirs, _migrate_scope_dirs


async def start_storage() -> None:
    auth.bootstrap_admin()  # 认证模式首启：创建引导 admin 并打印一次性 Key
    audit.init()  # PLAN 6.3：审计表建表 + 存量容量裁剪（失败不阻断启动）
    memories.cleanup_expired()  # PLAN 8.3：启动清理过期记忆（失败不阻断启动）
    packs.load_disabled_packs()  # PLAN 3.2 Q2：恢复禁用名单（须在 Agent 装配前）
    # v0.64：仅创建工作区内的默认上传/产出目录；外部共享根未挂载时不代建。
    file_assets.ensure_local_roots()
    # 多用户文件分域（v0.17.7 评审）：旧版单目录 uploads/outputs 的存量文件
    # 迁入 shared/ 域，保证升级后旧文件仍可按 shared 寻址（不迁则分域后找不到）
    await asyncio.to_thread(_migrate_legacy_file_dirs)
    # SEC-2（v0.17.32）：文件域改用 user_scope 哈希域名（防清洗碰撞），
    # 存量老域名目录一次性迁移到新名（幂等；碰撞/冲突场景不盲动 + WARNING）
    await asyncio.to_thread(_migrate_scope_dirs)

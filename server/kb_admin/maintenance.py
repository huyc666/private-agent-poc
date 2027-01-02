"""知识库管理：维护动作的用例层（写盘 + 审计 + 重建，24.5 自 routes/kb_admin.py 迁入）。

路由只负责守卫、请求校验、状态码映射与线程池调用；本模块同步执行，
调用方经 ``asyncio.to_thread`` 进入。重建/授权编辑等可被测试替换的协作者
一律经包属性 ``server.kb_admin`` 取用，保持既有 monkeypatch 锚点生效。
"""
from __future__ import annotations

import logging

from server.kb_admin.audit_trail import audit_action
from server.kb_admin.common import KbAdminError

logger = logging.getLogger("server.kb_admin")


def _best_effort_rebuild(name: str, operator: str, role: str, *,
                         skip_warning: str) -> dict | None:
    """重建索引并记审计；KbAdminError（如并发重建忙）仅告警，不阻塞已落盘的写动作。"""
    from server import kb_admin as _pkg

    try:
        stats = _pkg.rebuild_library(name)
    except KbAdminError as exc:
        logger.warning(skip_warning, name, exc)
        return None
    audit_action(operator, "重建知识库索引", name, role=role,
                 detail=f"{stats.get('docs', 0)} 份文档 / {stats.get('chunks', 0)} 块")
    return stats


def create_library_with_owner(name: str, operator: str, role: str = "") -> str:
    """新建空库并登记负责人；负责人登记失败不改建库结果，只记审计。"""
    from server import kb_admin as _pkg
    from server import kb_members

    message = _pkg.create_library(name)
    try:
        kb_members.register_owner(name, operator)
    except Exception as exc:
        logger.warning("[kb] 知识库负责人登记失败 %s: %s", name, type(exc).__name__)
        audit_action(operator, "知识库负责人登记失败", name, role=role,
                     detail=f"owner={operator}")
    else:
        audit_action(operator, "新建知识库", name, role=role, detail=f"owner={operator}")
    return message


def rebuild_with_audit(name: str, operator: str, role: str = "") -> dict:
    """重建索引并记审计（含耗时明细）。"""
    from server import kb_admin as _pkg

    stats = _pkg.rebuild_library(name)
    audit_action(
        operator, "重建知识库索引", name, role=role,
        detail=f"{stats.get('docs', 0)} 份文档 / {stats.get('chunks', 0)} 块 / "
               f"{stats.get('elapsed_ms', 0)}ms")
    return stats


def upload_document(name: str, doc: str, data: bytes, operator: str,
                    role: str = "") -> dict:
    """保存文档 → 记审计 → 尽力重建索引。"""
    from server import kb_admin as _pkg

    safe = _pkg.save_document(name, doc, data)
    audit_action(operator, "知识库文档上传", f"{name}/{safe}", role=role,
                 detail=f"{len(data)} bytes")
    rebuild = _best_effort_rebuild(
        name, operator, role, skip_warning="[kb] 上传后重建被跳过 %s: %s")
    return {"ok": True, "name": name, "doc": safe, "bytes": len(data),
            "rebuild": rebuild}


def delete_document_and_reindex(name: str, doc: str, operator: str,
                                role: str = "") -> dict:
    """删除文档 → 记审计 → 尽力重建索引。"""
    from server import kb_admin as _pkg

    safe = _pkg.delete_document(name, doc)
    audit_action(operator, "知识库文档删除", f"{name}/{safe}", role=role)
    rebuild = _best_effort_rebuild(
        name, operator, role, skip_warning="[kb] 删除后重建被跳过 %s: %s")
    return {"ok": True, "name": name, "doc": safe, "rebuild": rebuild}


def import_archive(name: str, filename: str, data: bytes, *, overwrite: bool,
                   operator: str, role: str = "") -> dict:
    """ZIP 批量导入 → 记审计 → 尽力重建一次索引。"""
    from server import kb_admin as _pkg

    result = _pkg.import_zip(name, filename, data, overwrite=overwrite)
    audit_action(operator, "知识库批量导入", name, role=role,
                 detail=f"{len(result['imported'])} 份 / {result['bytes']} bytes")
    rebuild = _best_effort_rebuild(
        name, operator, role, skip_warning="[kb] 导入后重建被跳过 %s: %s")
    return {"ok": True, **result, "rebuild": rebuild}


def apply_pack_scope(pack_name: str, *, knowledge_bases=None, allowed_roles=None,
                     allowed_departments=None, operator: str = "",
                     role: str = "") -> tuple[str, str]:
    """改写包授权；成功时热重载自定义工具并记审计，失败仅告警不改变落盘结果。"""
    from server import kb_admin as _pkg

    status, message = _pkg.update_pack_scope(
        pack_name, knowledge_bases=knowledge_bases,
        allowed_roles=allowed_roles, allowed_departments=allowed_departments)
    if status != "ok":
        return status, message
    try:
        from server import agent

        agent.maybe_reload_custom_tools()
    except Exception as exc:  # 授权已落盘；下一轮对话会再触发加载
        logger.warning("[kb] 授权更新后热重载失败：%s", type(exc).__name__)
    audit_action(operator, "修改包授权", pack_name, role=role, detail=message)
    return status, message

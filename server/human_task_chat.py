"""人工任务对话闭环：从用户消息中识别审批/提交意图，直接完结待办任务。

设计取舍（2026-11-28 确认）：结构化关键词解析，不交给模型判断。
- 模型不能自确认，关键词命中才动作，避免「模型替人签字」；
- 断网/模型故障时审批仍可用，不依赖 LLM 可用性。

支持的表达（示例）：
- 同意 / 批准 / 通过 / 可以 / 没问题 / 确认
- 不同意 / 驳回 / 拒绝 / 不通过
- 完成 / 已提交 / 已办 / 已处理（执行类节点）
- 附件：《uploads/财务部/发票.pdf》，随消息一起记入任务结果
- 指定任务：消息里带 tsk-xxxxxxxx（多个待办时用于消歧）
"""
import logging
import re

from . import notifications, orchestration as orch

logger = logging.getLogger(__name__)

_REJECT_WORDS = ("不同意", "不批准", "不通过", "不予批准", "驳回", "拒绝",
                 "不行", "不可以", "反对")
_APPROVE_WORDS = ("同意", "批准", "通过", "认可", "确认", "没问题", "赞成")
_SUBMIT_WORDS = ("已提交", "已完成", "办结", "已办", "已处理", "提交了",
                 "完成了", "已上传", "已采购", "已付款")

_TASK_ID_RE = re.compile(r"(tsk-[0-9a-f]{12})")
_BRIEF_SPLIT_RE = re.compile(r"[，,、；;。\n]")
_ATTACH_RE = re.compile(
    r"《([^》]+?\.(?:md|txt|docx|pdf|csv|xlsx|xls|json|png|jpg|jpeg))》"
    r"|\[\[附件[:：]\s*([^\]]+)\]\]",
    re.I)
_STRIP_RE = re.compile(r"[，。,.!！?？;；:：\s]+")
_BARE_YES_RE = re.compile(r"^(可以|行|好的|好|嗯)[吧了啊。！!，,\s]*$")


def parse_action(text: str) -> tuple[str, str, list[str]]:
    """解析消息意图，返回 (action, comment, attachments)。
    action ∈ approve / reject / submit / ""（无意图）。"""
    body = text or ""
    attachments = [m.group(1) or m.group(2) for m in _ATTACH_RE.finditer(body)]
    action = ""
    if any(w in body for w in _REJECT_WORDS):
        action = "reject"
    elif (any(w in body for w in _APPROVE_WORDS)
          or _BARE_YES_RE.match(body.strip())):
        action = "approve"
    elif any(w in body for w in _SUBMIT_WORDS):
        action = "submit"
    if not action:
        return "", "", attachments
    comment = _ATTACH_RE.sub(" ", body)
    for word in _REJECT_WORDS + _APPROVE_WORDS + _SUBMIT_WORDS:
        comment = comment.replace(word, " ")
    comment = _TASK_ID_RE.sub(" ", comment)
    comment = _STRIP_RE.sub(" ", comment).strip()
    return action, comment[:200], attachments


def _brief(text: str, limit: int = 48) -> str:
    """只展示当前步骤的首个动作，避免把后续步骤的材料带到当前提示里。"""
    value = (text or "").strip()
    if not value:
        return ""
    first = next((part.strip() for part in _BRIEF_SPLIT_RE.split(value)
                  if part.strip()), value)
    return first[:limit] + ("…" if len(first) > limit else "")


def _pending_tasks(username: str, is_admin: bool = False) -> list[dict]:
    with orch._HUMAN_TASKS_LOCK:
        return [
            {"task_id": tid, **task}
            for tid, task in orch._HUMAN_TASKS.items()
            if task["status"] == "pending"
            and (is_admin
                 or any(u["username"] == username for u in task["users"]))
        ]


def _pick_task(tasks: list[dict], text: str, session_id: str) -> dict | None:
    """选任务：显式 task_id > 当前会话 > 唯一待办；多个无法区分返回 None。"""
    match = _TASK_ID_RE.search(text or "")
    if match:
        for task in tasks:
            if task["task_id"] == match.group(1):
                return task
        return None
    same_session = [t for t in tasks if t["session_id"] == session_id]
    if len(same_session) == 1:
        return same_session[0]
    if len(tasks) == 1:
        return tasks[0]
    return None


def maybe_handle(message: str, session_id: str, username: str,
                 role: str = "") -> str | None:
    """若消息是在处理人工任务则完成任务并返回回复文案；否则返回 None。"""
    action, comment, attachments = parse_action(message)
    if not action:
        return None
    tasks = _pending_tasks(username, is_admin=(role == "admin"))
    if not tasks:
        return None
    task = _pick_task(tasks, message, session_id)
    if task is None:
        lines = [f"你有 {len(tasks)} 个待办任务，请指明要处理哪一个（回复中包含任务号）："]
        for t in tasks:
            lines.append(f"- {t['task_id']} · {t.get('workflow_name', '')}"
                         f" · {_brief(t.get('step_description', ''))}")
        return "\n".join(lines)

    label = {"approve": "同意", "reject": "驳回", "submit": "已完成"}[action]
    parts = [f"处理人：{username}", f"操作：{label}"]
    if comment:
        parts.append(f"意见：{comment}")
    if attachments:
        parts.append(f"附件：{', '.join(attachments)}")
    result_text = "\n".join(parts)
    if not orch.complete_human_task(task["task_id"], result_text,
                                    decision=action, completed_by=username):
        return None
    notifications.mark_task_read(task["task_id"], username)
    logger.info("[human-task] %s 完成 %s（%s）", username, task["task_id"], action)
    tail = "流程将继续后续步骤。" if action != "reject" else "流程已终止。"
    attach_note = (f"\n已记录附件：{', '.join(attachments)}"
                   if attachments else "")
    return (f"已记录你的处理结果（{label}）：{task.get('workflow_name', '')}"
            f" · {_brief(task.get('step_description', ''))}"
            f"（任务 {task['task_id']}）。{tail}{attach_note}")

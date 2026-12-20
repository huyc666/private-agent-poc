"""orchestration.constants: 从 server/orchestration.py 等价拆出。"""
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import yaml
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import StructuredTool

from .. import (audit, auth, config, custom_tools, db, file_assets,
                instance, packs, sessions, tools_builtin, usage)
from ..state import STATE

logger = logging.getLogger(__name__)

ORCH_TAG = "orchestration"

WORKER_TAG = "ma_worker"

MAX_STEPS = 8

MAX_ROLES = 8

GLOBAL_MAX_PARALLEL = 4

MAX_MODEL_CALLS = 24

MAX_PROMPT_LEN = 4000

MAX_FANOUT_LIMIT = 20

WORKER_TOOL_ROUNDS = 4

SAFE_BUILTIN_TOOL_NAMES = ("read_text_file", "list_uploaded_docs", "save_output_file")

SAFE_PACK_TOOL_NAMES = ("search_common_knowledge", "calculator", "get_current_time",
                        "search_hr_knowledge", "search_finance_knowledge",
                        "get_current_weather")

SAFE_MCP_TOOL_NAMES = ("get_city_weather",)

FORBIDDEN_TOOL_NAMES = frozenset({
    "delete_workspace_file", "create_skill", "delete_skill", "update_skill",
    "create_custom_tool", "delete_custom_tool", "update_custom_tool",
    "run_custom_tool", "enable_pack", "disable_pack", "create_pack",
    "delete_pack", "sign_pack", "run_python_code", "orchestrate_subtasks",
    "create_orchestration", "run_orchestration", "add_user", "delete_user",
    "list_users", "delete_uploaded_file",
    # 4.2：调度登记类工具（防编排递归建/删调度）
    "create_schedule", "delete_schedule",
    # 4.3：草稿生成/确认类工具（防编排递归生成或自确认草稿）
    "draft_orchestration_from_doc", "confirm_orchestration_draft",
    "list_orchestration_drafts", "discard_orchestration_draft",
    # 7.4：沙箱镜像重建（部署动作，需审批；编排不得触发）
    "rebuild_sandbox_image",
    # 18.2：共享知识库协作流工具（成员/负责人变更走审批门；编排不得触发）
    "kb_list_libraries", "kb_create_library", "kb_apply_join",
    "kb_invite_member", "kb_list_members", "kb_remove_member",
    "kb_transfer_owner", "kb_list_my_approvals", "kb_decide_request",
})

DRAFT_TOOL_ALLOWLIST = frozenset({
    "read_text_file", "list_uploaded_docs", "save_output_file",
    "search_common_knowledge", "calculator", "get_current_time",
    "search_hr_knowledge", "search_finance_knowledge",
})

MAX_DOC_CHARS = 20000

MAX_DRAFTS_PER_SCOPE = 20

MAX_DRAFT_YAML_BYTES = 64 * 1024

MAX_GENERATION_NOTES = 1000

MAX_TASK_ATTACHMENTS = 10

ATTACHMENT_PREVIEW_CHARS = 3000

MAX_REQUIREMENTS_CHARS = MAX_DOC_CHARS

_DRAFT_ID_RE = re.compile(r"^drf-[0-9a-f]{12}$")

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")

_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z]:(?=[A-Za-z0-9._~\\/])"
    r"|/(?:etc|home|root|var|usr|tmp|opt|proc|sys|srv|data|mnt)/"
    r"|~/"
    r"|\\\\[^\\\s]+\\[^\\\s]+)")

_TOP_KEYS = {"name", "version", "description", "max_parallel", "on_error",
             "roles", "steps", "aggregate", "params", "task_template"}

_ROLE_KEYS = {"id", "name", "prompt", "tools", "type", "user_mapping"}

_STEP_KEYS = {"id", "role", "mode", "fanout", "inputs", "description"}

_AGG_KEYS = {"role", "inputs"}

_PARAM_KEYS = {"name", "type", "description", "required", "default"}

_PARAM_TYPES = ("string", "int", "float", "bool")

_PARAM_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,29}$")

_TEMPLATE_REF_RE = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")

RESERVED_TEMPLATE_VARS = ("event_path", "event_id", "event_uploader")

MAX_PARAM_VALUE_LEN = 2000          # 单个参数值运行期长度上限（防成本放大）

INSTANCE_OUTPUT_TRUNCATE = 2000     # 每个产出留存上限（与工具结果截断同口径）

INSTANCE_SUMMARY_TRUNCATE = 2000

INSTANCE_ERROR_TRUNCATE = 500

STEP_DETAIL_TRUNCATE = 2000         # 流程图节点处理意见/结果留存上限

WF_PROGRESS_EVENT = "wf_progress"   # 进度 custom event 名（SSE 侧白名单）

class _Abort(Exception):
    """编排主动中止（栅栏/预算），与普通执行异常区分。"""

class _FenceAbort(_Abort):
    pass

class _BudgetAbort(_Abort):
    pass

def definition_hash(definition: dict) -> str:
    """定义内容摘要（执行前快照用；排序键保证同一内容稳定）。"""
    raw = json.dumps(definition, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

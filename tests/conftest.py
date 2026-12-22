"""测试环境隔离。

关键约定：server.config 在 import 时读取环境变量，因此必须在任何 server
模块导入**之前**把全部路径类变量指到临时目录——本文件在 pytest 收集阶段
最先被加载，在模块顶层完成设置（绝不触碰项目运行数据 state.db / uploads/
outputs/ skills/ packs/ custom_tools/ .env）。

运行期隔离：config 的路径值（STATE_DB / *_DIR / TOOL_WORKSPACE 等）都在
函数调用时读取，autouse fixture 对每个测试再打补丁到 pytest 管理的
tmp_path，实现测试间零串扰。
"""
import os
import sys
import tempfile
import contextvars
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
# P18.3：包工具在 local 模式 import 共享纯函数助手 kb_rerank / formula_eval
sys.path.insert(0, str(PROJECT_ROOT / "server"))

# ---- import 前的全局环境（会话级兜底；dotenv 不会覆盖已存在的环境变量）----
_TMP = Path(tempfile.mkdtemp(prefix="pa_poc_tests_"))
_ENV_DEFAULTS = {
    "STATE_DB": str(_TMP / "state.db"),
    "USAGE_DB": str(_TMP / "usage.db"),
    "MOCK_LLM": "true",            # 不依赖任何 GPU/模型
    "AUTH_ENABLED": "true",        # 默认测认证路径；开放模式按用例单独关
    "MCP_ENABLED": "false",         # 不拉 MCP 子进程
    "TOOL_WORKSPACE": str(_TMP / "workspace"),
    "SKILLS_DIR": str(_TMP / "skills"),
    "PERSONAL_SKILLS_DIR": str(_TMP / "skills_personal"),
    "CUSTOM_TOOLS_DIR": str(_TMP / "custom_tools"),
    "PERSONAL_CUSTOM_TOOLS_DIR": str(_TMP / "custom_tools_personal"),
    "PACKS_DIR": str(_TMP / "packs"),
    "ORCHESTRATIONS_DIR": str(_TMP / "orchestrations"),
    "PERSONAL_ORCHESTRATIONS_DIR": str(_TMP / "orchestrations_personal"),
    "ORCHESTRATION_DRAFTS_DIR": str(_TMP / "orchestration_drafts"),
    "CONNECTORS_DIR": str(_TMP / "connectors"),
    "CONNECTORS_ENABLED": "true",
    "LDAP_ENABLED": "false",       # 目录认证默认关闭；用例内显式开启并 mock
    "LOG_DIR": str(_TMP / "logs"),  # 6.9 文件日志不写仓库 logs/
    "LANGFUSE_ENABLED": "false",   # 观测默认关闭
    "SANDBOX_URL": "",              # 沙箱不可达 → auto 模式回退 local / fail-closed
    "PACK_SIGNING_KEY": "",
    "AUTH_BOOTSTRAP_ADMIN": "",
    "SCHEDULER_ALERT_WEBHOOK": "",
    "SCHEDULER_ALERT_THRESHOLD": "3",
    "SCHEDULER_ALERT_WINDOW_SECONDS": "3600",
    "SCHEDULER_ALERT_TIMEOUT": "5.0",
    "SCHEDULER_ALERT_HEADERS": "",
    "RERANK_ENABLED": "",
    "RERANK_MODEL": "",
    "RERANK_CACHE_DIR": "",
    "RERANK_CANDIDATES": "",
    "RERANK_TIMEOUT": "",
    "RERANK_PROBE_TIMEOUT": "",
    "RERANK_SERVICE_HOST": "",
    "RERANK_SERVICE_PORT": "",
    "RERANK_SERVICE_URL": "",
}


def _apply_env_defaults(environ) -> None:
    """把隔离默认值写入 environ（纯函数，便于单测覆盖保留分支）。

    门控真实模型运行（RUN_LLM_TESTS）时保留外部 MOCK_LLM 与 SANDBOX_URL；
    非门控运行一律强制回隔离默认值——否则同一 shell 里先跑门控再跑默认
    套件会真连沙箱（安全复审 M2）。
    """
    gated = bool(environ.get("RUN_LLM_TESTS"))
    for key, value in _ENV_DEFAULTS.items():
        if key == "MOCK_LLM" and gated:
            continue
        if key == "SANDBOX_URL" and gated and environ.get("SANDBOX_URL"):
            continue
        environ[key] = value


_apply_env_defaults(os.environ)

import pytest  # noqa: E402  （须在 sys.path/env 设置之后）

from server import (auth, config, custom_tools, packs, sessions, skills,
                    usage)  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """每个测试独立的状态库与目录（config 值在调用时读取，可安全打补丁）。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(config, "STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setattr(config, "USAGE_DB", str(tmp_path / "usage.db"))
    monkeypatch.setattr(config, "TOOL_WORKSPACE", ws)
    monkeypatch.setattr(config, "UPLOADS_DIR", ws / "uploads")
    monkeypatch.setattr(config, "OUTPUTS_DIR", ws / "outputs")
    monkeypatch.setattr(config, "KB_HOME", ws / "kb")
    monkeypatch.setattr(config, "SKILLS_DIR", tmp_path / "skills")
    monkeypatch.setattr(config, "PERSONAL_SKILLS_DIR", tmp_path / "skills_personal")
    monkeypatch.setattr(config, "CUSTOM_TOOLS_DIR", tmp_path / "custom_tools")
    monkeypatch.setattr(config, "PERSONAL_CUSTOM_TOOLS_DIR", tmp_path / "custom_tools_personal")
    monkeypatch.setattr(config, "PACKS_DIR", tmp_path / "packs")
    monkeypatch.setattr(config, "ORCHESTRATIONS_DIR", tmp_path / "orchestrations")
    monkeypatch.setattr(config, "PERSONAL_ORCHESTRATIONS_DIR", tmp_path / "orchestrations_personal")
    # 4.3 草稿目录（实现前该常量尚不存在，raising=False 保证可先收集测试）
    monkeypatch.setattr(config, "ORCHESTRATION_DRAFTS_DIR",
                        tmp_path / "orchestration_drafts", raising=False)
    # 7.3 包市场索引目录（packs/ 隔离但索引默认指项目 data/，必须逐测试
    # 隔离避免污染真实仓库；raising=False 兼容红测试阶段常量不存在）
    monkeypatch.setattr(config, "PACK_MARKET_INDEX_DIR",
                        tmp_path / "packs_market", raising=False)
    monkeypatch.setattr(config, "PACK_MARKET_REMOTE_INDEX_URL", "",
                        raising=False)
    monkeypatch.setattr(config, "PACK_MARKET_ALLOW_INSECURE_HTTP", False,
                        raising=False)
    # 7.1 企业连接器注册表目录（默认指仓库 connectors/，必须逐测试隔离，
    # 否则仓库里的示例连接器会串进无关用例）
    monkeypatch.setattr(config, "CONNECTORS_DIR",
                        tmp_path / "connectors", raising=False)
    monkeypatch.setattr(config, "CONNECTORS_ENABLED", True, raising=False)
    # 7.2 目录认证：默认关闭，且清掉可能从真实环境带入的连接参数
    monkeypatch.setattr(config, "LDAP_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "LDAP_SERVER_URL", "", raising=False)
    monkeypatch.setattr(config, "LDAP_BASE_DN", "", raising=False)
    monkeypatch.setattr(config, "LDAP_BIND_DN", "", raising=False)
    monkeypatch.setattr(config, "LDAP_BIND_PASSWORD", "", raising=False)
    monkeypatch.setattr(config, "LDAP_USER_FILTER", "", raising=False)
    monkeypatch.setattr(config, "LDAP_AUTO_PROVISION", True, raising=False)
    monkeypatch.setattr(config, "LDAP_DEFAULT_ROLE", "user", raising=False)
    # 7.4 沙箱镜像自动构建：默认关闭、清单写到临时目录（不碰仓库 sandbox/），
    # 且清掉模块探测缓存
    monkeypatch.setattr(config, "SANDBOX_AUTO_BUILD", False, raising=False)
    monkeypatch.setattr(config, "SANDBOX_REQUIREMENTS_FILE",
                        tmp_path / "sandbox" / "requirements.pack.txt",
                        raising=False)
    monkeypatch.setattr(config, "SANDBOX_PIP_INDEX_URL",
                        "https://pypi.example.invalid/simple", raising=False)
    monkeypatch.setattr(config, "SANDBOX_BUILD_TIMEOUT", 5.0, raising=False)
    # v0.35.0 审批异步化：pending 保留期压短、后台 resume 预算压短，
    # 避免用例意外长等；worker 轮询间隔仅兜底（测试直接调 resume_once/scan_once）
    monkeypatch.setattr(config, "APPROVAL_TTL", 3600.0, raising=False)
    monkeypatch.setattr(config, "APPROVAL_RESUME_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(config, "APPROVAL_WORKER_INTERVAL", 30.0, raising=False)
    # 6.9 系统错误日志：逐测试指到 tmp（否则 root logger 会写仓库 logs/）
    monkeypatch.setattr(config, "LOG_FILE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs", raising=False)
    monkeypatch.setattr(config, "LOG_RETENTION_DAYS", 7, raising=False)
    monkeypatch.setattr(config, "LOG_LEVEL", "INFO", raising=False)
    monkeypatch.setattr(config, "LOG_AUDIT_LEVEL", "CRITICAL", raising=False)
    monkeypatch.setattr(config, "LOG_MAX_QUERY_LINES", 20000, raising=False)
    monkeypatch.setattr(config, "LOG_MAX_ITEM_CHARS", 8000, raising=False)
    try:
        from server import errorlog
        errorlog.shutdown()  # 摘掉上一用例残留的 handler（指向已删除的 tmp）
    except ImportError:
        pass  # 红测试阶段：模块尚不存在
    try:
        from server import sandbox_build
        sandbox_build.invalidate_modules_cache()
    except ImportError:
        pass  # 红测试阶段：模块尚不存在
    try:
        from server import connectors
        connectors.invalidate_cache()
    except ImportError:
        pass  # 红测试阶段：模块尚不存在
    try:
        from server import pack_market
        pack_market.invalidate_index_cache()
    except ImportError:
        pass  # 红测试阶段：模块尚不存在
    # 模块级缓存 / 内存态复位
    packs.invalidate_scan_cache()
    packs._disabled.clear()
    packs._injected_env.clear()
    skills.reset_extra_dirs()
    custom_tools._up_cache["t"] = 0.0
    # tombstone 进程内缓存（v0.17.38）随 STATE_DB 逐测试切换一并清空，
    # 否则上一测试（独立库）的已删会话会以同 ID 污染本测试的栅栏判定
    sessions._deleted_cache.clear()
    # 编排工具集缓存（v0.17.44）按定义 hash+身份缓存，逐测试切换包/工具后清空
    from server import orchestration
    orchestration._TOOL_CACHE.clear()
    # 对话上下文复位（多用户隔离用例依赖 usage.current_user）
    current_task = getattr(
        usage, "current_task",
        contextvars.ContextVar("usage_task", default=""))
    tokens = [usage.current_user.set("anonymous"),
              usage.current_session.set(""),
              usage.current_run.set(""),
              current_task.set(""),
              # 编排代际栅栏上下文（v0.17.44）逐测试复位
              usage.current_generation.set(None),
              # 请求级身份快照（v0.17.39）逐测试复位，防跨用例泄漏
              usage.current_identity.set(None)]
    yield
    usage.current_user.reset(tokens[0])
    usage.current_session.reset(tokens[1])
    usage.current_run.reset(tokens[2])
    current_task.reset(tokens[3])
    usage.current_generation.reset(tokens[4])
    usage.current_identity.reset(tokens[5])
    try:
        from server import errorlog
        errorlog.shutdown()
    except ImportError:
        pass


@pytest.fixture
def make_user():
    """在隔离 STATE_DB 中创建用户（返回一次性 pak- Key）。"""
    def _make(username: str, role: str = "user") -> str:
        key = auth.add_user(username, role=role)
        assert key, f"用户 {username} 创建失败"
        return key
    return _make


@pytest.fixture
def login_as(make_user):
    """创建用户并切换对话上下文身份（工具侧权限判断据此取角色）。"""
    def _login(username: str, role: str = "user") -> str:
        make_user(username, role=role)
        usage.current_user.set(username)
        return username
    return _login


@pytest.fixture
def client_factory():
    """FastAPI TestClient 工厂（带 lifespan：mock 模式装配 Agent 图）。"""
    from fastapi.testclient import TestClient
    from server.main import app

    def _client():
        return TestClient(app)
    return _client

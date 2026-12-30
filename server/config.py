"""配置：全部通过环境变量驱动，私有化部署友好。"""
import hashlib
import logging
import math
import os
import re
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_num(name: str, default, cast, *, minimum=None, zero_ok=True):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = cast(raw)
    except (TypeError, ValueError):
        logger.warning("[config] %s 非法，回退默认值 %s", name, default)
        return default
    if (minimum is not None and val < minimum) or (not zero_ok and val == 0):
        logger.warning("[config] %s 越界，回退默认值 %s", name, default)
        return default
    return val


def _env_finite(name: str, default, cast, *, minimum=None):
    """数值配置读取（v0.84）：拒绝 nan/inf，避免不可解析的告警阈值/超时生效。"""
    val = _env_num(name, default, cast, minimum=minimum)
    if isinstance(val, float) and not math.isfinite(val):
        logger.warning("[config] %s 非有限数值，回退默认值 %s", name, default)
        return default
    return val


# ---- LLM ----
# 直连 vLLM：LLM_BASE_URL=http://<GPU机器>:8000/v1, LLM_API_KEY=EMPTY
# 走 LiteLLM 网关（生产推荐，限流/审计/fallback）：LLM_BASE_URL=http://127.0.0.1:4000/v1,
#   LLM_API_KEY=<网关 master_key>，MODEL_NAME 用网关里的逻辑模型名（如 qwen-27b）
MOCK_LLM = os.environ.get("MOCK_LLM", "true").lower() in ("1", "true", "yes")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:8000/v1")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "EMPTY")
MODEL_NAME = os.environ.get("MODEL_NAME", "qwen-27b")
# 就绪探针（v0.65）：真实模型默认探测 {LLM_BASE_URL}/models，可用网关健康
# 端点覆盖；只验证 HTTP 2xx，不发送推理请求。
LLM_READINESS_URL = os.environ.get("LLM_READINESS_URL", "").strip()
READINESS_CHECK_TIMEOUT = float(
    os.environ.get("READINESS_CHECK_TIMEOUT", "2.0"))
READINESS_TOTAL_TIMEOUT = float(
    os.environ.get("READINESS_TOTAL_TIMEOUT", "5.0"))
TEMPERATURE = float(os.environ.get("TEMPERATURE", "0.7"))
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "2048"))
# v0.67 容量治理：单次模型请求超时/重试、消息长度、整轮墙钟。
LLM_REQUEST_TIMEOUT = _env_num(
    "LLM_REQUEST_TIMEOUT", 60.0, float, minimum=0.001)
LLM_MAX_RETRIES = _env_num(
    "LLM_MAX_RETRIES", 2, int, minimum=0)
CHAT_MAX_MESSAGE_CHARS = _env_num(
    "CHAT_MAX_MESSAGE_CHARS", 8000, int, minimum=1)
CHAT_TURN_TIMEOUT = _env_num(
    "CHAT_TURN_TIMEOUT", 300.0, float, minimum=0.001)
# 草稿生成默认关闭推理：DeepSeek 推理 token 会挤占 YAML 正文预算；
# 非 DeepSeek 模型默认不传该字段，避免不兼容网关拒绝未知参数。
DRAFT_REASONING_EFFORT = os.environ.get(
    "DRAFT_REASONING_EFFORT",
    "none" if MODEL_NAME.lower().startswith("deepseek") else "").strip()
# 单轮对话的 LangGraph 递归上限（一次用户输入内的图执行超步上限）。
# 默认 60：多工具链路（检索/读写文件/启停流程）通常 10-30 步，
# LangGraph 默认 25 偏紧，长链路会被误判为「模型调用失败」。
AGENT_RECURSION_LIMIT = int(os.environ.get("AGENT_RECURSION_LIMIT", "60"))

# ---- MCP ----
MCP_ENABLED = os.environ.get("MCP_ENABLED", "true").lower() in ("1", "true", "yes")
MCP_SERVER_SCRIPT = PROJECT_ROOT / "tools" / "local_tools_server.py"

# ---- 工具沙箱边界：read_text_file 只能读这个目录以内 ----
TOOL_WORKSPACE = Path(os.environ.get("TOOL_WORKSPACE", str(PROJECT_ROOT))).resolve()


def _default_backup_dir() -> Path:
    """备份介质默认放在工作区外，避免模型经 read_text_file 读取 dump。"""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or
                    (Path.home() / "AppData" / "Local"))
        return base / "PAP" / "backups"
    if os.uname().sysname == "Darwin":
        return Path.home() / "Library" / "Application Support" / "PAP" / "backups"
    state_home = Path(os.environ.get("XDG_STATE_HOME") or
                      (Path.home() / ".local" / "state"))
    return state_home / "pap" / "backups"


# ---- PostgreSQL 备份（v0.61）----
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", str(_default_backup_dir()))).expanduser()
BACKUP_ALLOW_WORKSPACE = os.environ.get(
    "BACKUP_ALLOW_WORKSPACE", "false").lower() in ("1", "true", "yes")
BACKUP_MAX_AGE_HOURS = int(os.environ.get("BACKUP_MAX_AGE_HOURS", "24"))
BACKUP_RETENTION_DAYS = int(os.environ.get("BACKUP_RETENTION_DAYS", "14"))
BACKUP_MIN_KEEP = int(os.environ.get("BACKUP_MIN_KEEP", "3"))
# 文档上传 / 模型输出目录（v0.64）：可指向 NFSv4.1+/SMB3 挂载目录实现多节点共享。
# 默认仍在 TOOL_WORKSPACE 内，保持模型 read_text_file 直接可读与既有迁移行为；
# 外部共享根由部署显式配置，启动时不做自动迁移（详见 docs/DEPLOYMENT.md）。
UPLOADS_DIR = Path(os.environ.get(
    "UPLOADS_DIR", str(TOOL_WORKSPACE / "uploads"))).expanduser().resolve()
OUTPUTS_DIR = Path(os.environ.get(
    "OUTPUTS_DIR", str(TOOL_WORKSPACE / "outputs"))).expanduser().resolve()
# 知识库根目录（kb/<pack>/ 与 kb.db）。多节点共享时指向同一挂载目录。
KB_HOME = Path(os.environ.get(
    "KB_HOME", str(PROJECT_ROOT / "kb"))).expanduser().resolve()


def scope_clean(username: str) -> str:
    """身份 → 文件域目录名（uploads/outputs 的用户子目录，多用户隔离 v0.17.7）。
    非法字符归一为下划线、48 字限长、空值回退 shared。端点侧与工具侧
    （tools_builtin 经 usage.current_user 取身份）共用同一规则，保证寻址一致。"""
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "_", (username or "").strip())
    return s.strip("_")[:48] or "shared"


def user_scope(username: str) -> str:
    """身份 → 唯一文件域目录名（SEC-2，v0.17.32）：scope_clean 基名 + 原始
    用户名 SHA-256 前 8 位后缀，彻底消除清洗碰撞（a@b 与 a_b 清洗后同名
    不再共享 uploads/outputs/专属技能/专属工具目录）。回退 shared 不带
    后缀（开放模式遗留共享域兼容）。存量老域名目录由 main._migrate_scope_dirs
    启动时 rename 迁移；哈希输入为 strip 后的原始用户名（与 add_user 落库口径
    一致），基名由 scope_clean 清洗（对含哈希后缀的目录名再清洗仍幂等）。"""
    base = scope_clean(username)
    if base == "shared":
        return "shared"
    digest = hashlib.sha256(
        (username or "").strip().encode("utf-8")).hexdigest()[:8]
    return f"{base}-{digest}"


def scope_segment(name: str) -> str:
    """URL 域段清洗（评审修复 C2，v0.17.32）：与 scope_clean 同字符集清洗与
    shared 回退，但长度上限放宽到 57——user_scope 域名 = 48 字基名 + '-' +
    8 位 hex，最长 57 字符；此前 URL 寻址侧沿用 scope_clean 的 48 字截断，
    基名 ≥40 字用户的哈希后缀被截掉，approver/admin 全局视图按 URL 寻址
    其域即 404。仅用于 URL 中已生成域名的二次校验；用户名→域名仍走
    user_scope。"""
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "_", (name or "").strip())
    return s.strip("_")[:57] or "shared"

# 单文件大小上限（MB），防超大文件灌爆内存/磁盘
UPLOAD_MAX_MB = int(os.environ.get("UPLOAD_MAX_MB", "10"))

# ---- 上下文压缩（v0.17.7：滑动窗口 + 滚动摘要，只改模型视野不动历史）----
# 历史估算 token 超过「模型窗口 × 比例」时触发：窗口外旧消息滚动摘要注入模型视野；
# checkpointer 原始历史完整保留（界面恢复/审计不受影响）。按 token 而非轮数触发。
CONTEXT_COMPACT_ENABLED = os.environ.get("CONTEXT_COMPACT_ENABLED", "true").lower() in ("1", "true", "yes")
# v0.17.33（复验 R4）：默认对齐自带 vLLM 窗口（32768）——此前默认 128000，
# 长会话在压缩触发前先超 32k 模型窗口（文档警示不改变默认行为）；大窗口
# 模型部署须显式设 128000
CONTEXT_MAX_TOKENS = int(os.environ.get("CONTEXT_MAX_TOKENS", "32768"))        # 模型上下文窗口
CONTEXT_COMPACT_RATIO = float(os.environ.get("CONTEXT_COMPACT_RATIO", "0.6"))   # 触发比例
CONTEXT_RECENT_TOKENS = int(os.environ.get("CONTEXT_RECENT_TOKENS", "8000"))    # 永不裁的近期窗口
CONTEXT_SUMMARY_HYSTERESIS_TOKENS = int(os.environ.get("CONTEXT_SUMMARY_HYSTERESIS_TOKENS", "4000"))  # 重摘滞回

# 文本类文件白名单后缀（上传与模型输出共用）：可执行二进制一律不在名单内
FILE_TEXT_EXTS = {".md", ".markdown", ".txt", ".csv", ".tsv", ".json",
                  ".yaml", ".yml", ".xml", ".html", ".htm", ".py", ".js", ".ts",
                  ".java", ".go", ".rs", ".sql", ".sh", ".bat",
                  ".ini", ".cfg", ".conf", ".toml", ".log", ".rst"}

# ---- 天气工具（Open-Meteo，免费无需 key；内网可改为内部代理地址）----
WEATHER_GEOCODING_URL = os.environ.get(
    "WEATHER_GEOCODING_URL", "https://geocoding-api.open-meteo.com/v1/search")
WEATHER_API_URL = os.environ.get(
    "WEATHER_API_URL", "https://api.open-meteo.com/v1/forecast")
WEATHER_TIMEOUT = float(os.environ.get("WEATHER_TIMEOUT", "10"))

# ---- 代码执行沙箱 ----
# 未配置时 run_python_code 工具拒绝执行（fail-closed：不允许未隔离的代码执行）
SANDBOX_URL = os.environ.get("SANDBOX_URL", "")
SANDBOX_TIMEOUT = float(os.environ.get("SANDBOX_TIMEOUT", "20"))
# 沙箱共享令牌（v0.17.1 安全加固）：Agent 调用沙箱 /run 与 /run_tool 时携带
# X-Sandbox-Token 头；沙箱侧配置了 SANDBOX_AUTH_TOKEN 后校验该头，不匹配拒绝。
# 留空 = 不携带（兼容未启用鉴权的既有沙箱部署）。生产建议生成随机值：
# python -c "import secrets; print(secrets.token_hex(32))"
SANDBOX_AUTH_TOKEN = os.environ.get("SANDBOX_AUTH_TOKEN", "")

# ---- 自定义工具执行模式（SEC-3，v0.17.32）----
# 显式指定 auto / local / sandbox；未显式配置时按运行模式联动默认：
# Mock 模式（开发）= auto（沙箱优先，不可达回退主进程，方便离线开发）；
# 真实 LLM 模式 = sandbox（沙箱不可达 fail-closed，生产不得静默把工具代码
# 放进主进程执行）。auto 回退 local 会打显著 WARNING（60s 限频）。
CUSTOM_TOOLS_EXEC = os.environ.get("CUSTOM_TOOLS_EXEC", "").strip().lower()

# ---- 用户生成代码的 import 管控（v0.48.0 P0）----
# 对话/文档生成的工具代码默认强制 import 白名单（strict=True）：
# local 模式下工具在主进程 exec_module，import server 可拿到数据库句柄与密钥，
# 是真提权面。存量包的扫描期体检只查拒绝表（strict=False），不受本开关影响。
SANDBOX_TOOL_IMPORT_STRICT = os.environ.get(
    "SANDBOX_TOOL_IMPORT_STRICT", "true").lower() in ("1", "true", "yes")
# 追加白名单（逗号分隔）：部署方确有需要时放宽，默认空
SANDBOX_TOOL_ALLOWED_MODULES = {
    m.strip() for m in os.environ.get("SANDBOX_TOOL_ALLOWED_MODULES", "").split(",")
    if m.strip()
}
# 命中本清单的包在 Mock 开发模式下可走主进程本地执行（v0.48.0 P1）。
# v0.66 起默认空集合：沙箱镜像已预装 numpy/fastembed 并挂载只读 kb，
# 生产与真实模型模式一律走沙箱；该配置仅保留给离线开发环境。
SANDBOX_LOCAL_PACKS = {
    p.strip()
    for p in os.environ.get(
        "SANDBOX_LOCAL_PACKS", ""
    ).split(",")
    if p.strip()
}

# ---- 文档转领域包草稿（v0.48.0）----
_pd = os.environ.get
PACK_DRAFTS_DIR = Path(_pd("PACK_DRAFTS_DIR",
                           str(PROJECT_ROOT / "data" / "pack_drafts")))
PACK_DRAFT_MAX_MODELS = int(_pd("PACK_DRAFT_MAX_MODELS", "3"))
PACK_DRAFT_MAX_DOC_CHARS = int(_pd("PACK_DRAFT_MAX_DOC_CHARS", "20000"))
PACK_DRAFT_MAX_TOTAL_BYTES = int(_pd("PACK_DRAFT_MAX_TOTAL_BYTES",
                                     str(2 * 1024 * 1024)))
PACK_DRAFT_MAX_PENDING = int(_pd("PACK_DRAFT_MAX_PENDING", "10"))
PACK_DRAFT_TTL_DAYS = int(_pd("PACK_DRAFT_TTL_DAYS", "30"))

# ---- 沙箱镜像自动构建（PLAN 7.4，v0.28.0）----
# 领域包在 pack.yaml 声明 requires_modules 后，模块必须存在于**执行环境**：
# local 模式 = Agent 进程；sandbox 模式 = 沙箱镜像。自动构建按全部已扫描包的
# requires_modules 汇总生成 sandbox/requirements.pack.txt，再 docker compose build。
# 默认关闭：构建会拉取 pip 依赖并重建容器，属部署动作，应由管理员显式触发
# （管理端点 /api/admin/sandbox/rebuild 或内置工具 rebuild_sandbox_image）。
SANDBOX_AUTO_BUILD = os.environ.get("SANDBOX_AUTO_BUILD", "false").lower() in ("1", "true", "yes")
# 构建期 pip 源（运行期沙箱无出网，构建期可用；内网部署改内部镜像源）
SANDBOX_PIP_INDEX_URL = os.environ.get(
    "SANDBOX_PIP_INDEX_URL", "https://pypi.tuna.tsinghua.edu.cn/simple").strip()
# 镜像构建超时（秒）：pip 装大包（pandas/numpy）在慢网络下可能数分钟
SANDBOX_BUILD_TIMEOUT = float(os.environ.get("SANDBOX_BUILD_TIMEOUT", "900"))
# 依赖清单落盘位置：必须在 sandbox/ 构建上下文内（compose build: ../sandbox）
SANDBOX_REQUIREMENTS_FILE = Path(os.environ.get(
    "SANDBOX_REQUIREMENTS_FILE",
    str(PROJECT_ROOT / "sandbox" / "requirements.pack.txt")))
SANDBOX_COMPOSE_FILE = Path(os.environ.get(
    "SANDBOX_COMPOSE_FILE",
    str(PROJECT_ROOT / "docker" / "docker-compose.sandbox.yml")))

# ---- 系统错误日志（PLAN 6.9，v0.29.0）----
# 统一文件日志：按日切换 logs/pap-YYYYMMDD.log，默认保留 7 天（含当天）。
# 关闭 LOG_FILE_ENABLED 只保留控制台输出（测试默认逐用例指到 tmp 目录）。
LOG_FILE_ENABLED = os.environ.get(
    "LOG_FILE_ENABLED", "true").lower() in ("1", "true", "yes")
LOG_DIR = Path(os.environ.get("LOG_DIR", str(PROJECT_ROOT / "logs")))
LOG_RETENTION_DAYS = int(os.environ.get("LOG_RETENTION_DAYS", "7"))
# root logger 级别（写入文件）；控制台 handler 固定 WARNING 以保持既有噪声水平
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
# 达到该级别的日志同步写 audit_log（who/when/what + traceback 尾部）
LOG_AUDIT_LEVEL = os.environ.get("LOG_AUDIT_LEVEL", "CRITICAL").strip().upper()
# 查询端点单文件最多解析行数与单条记录返回上限（防大文件/超长栈拖垮响应）
LOG_MAX_QUERY_LINES = int(os.environ.get("LOG_MAX_QUERY_LINES", "20000"))
LOG_MAX_ITEM_CHARS = int(os.environ.get("LOG_MAX_ITEM_CHARS", "8000"))

# ---- Skills 目录 ----
SKILLS_DIR = Path(os.environ.get("SKILLS_DIR", str(PROJECT_ROOT / "skills"))).resolve()
# 用户专属技能目录（v0.17.9）：user 角色创建的技能落到 skills_personal/<域>/，
# 仅本人会话可见可用；approver/admin 创建的进通用 skills/（全员共享）。
# 专属技能索引按请求身份动态注入（不参与图重建签名）
PERSONAL_SKILLS_DIR = Path(os.environ.get(
    "PERSONAL_SKILLS_DIR", str(PROJECT_ROOT / "skills_personal"))).resolve()

# ---- 自定义工具目录（对话式创建，免重启热加载）----
CUSTOM_TOOLS_DIR = Path(os.environ.get("CUSTOM_TOOLS_DIR", str(PROJECT_ROOT / "custom_tools"))).resolve()
# 用户专属自定义工具目录（v0.17.12）：user 角色创建的工具落到
# custom_tools_personal/<域>/，仅本人会话可见可用（与技能层同机制：
# 清单按请求身份过滤 + 执行时归属校验，不做按用户缓存图）；
# approver/admin 创建的进通用 custom_tools/（全员共享，仍走审批门）。
PERSONAL_CUSTOM_TOOLS_DIR = Path(os.environ.get(
    "PERSONAL_CUSTOM_TOOLS_DIR", str(PROJECT_ROOT / "custom_tools_personal"))).resolve()

# ---- 编排定义目录（v0.17.44，PLAN 5.1）：与 packs/skills 同资产模型----
# 全局定义全员可见（approver/admin/开放模式创建，走审批）；个人定义仅本人可见
# （user 角色自助）。执行前按内容 hash 快照，运行中改文件不影响本次语义。
ORCHESTRATIONS_DIR = Path(os.environ.get(
    "ORCHESTRATIONS_DIR", str(PROJECT_ROOT / "orchestrations"))).resolve()
PERSONAL_ORCHESTRATIONS_DIR = Path(os.environ.get(
    "PERSONAL_ORCHESTRATIONS_DIR", str(PROJECT_ROOT / "orchestrations_personal"))).resolve()
# 4.3 流程草稿（惰性区）：与可用定义物理分离，执行链路不可见。
# 目录按写入域再分一层：user 角色为 user_scope，approver/admin/开放模式为 global。
ORCHESTRATION_DRAFTS_DIR = Path(os.environ.get(
    "ORCHESTRATION_DRAFTS_DIR",
    str(TOOL_WORKSPACE / "orchestration_drafts"))).resolve()


# ---- 运行时数据目录（v0.17.19：SQLite 运行库归位 data/，根目录只放工程文件）----
_DATA_DIR = PROJECT_ROOT / "data"
try:
    _DATA_DIR.mkdir(exist_ok=True)
except OSError as e:
    logger.error(f"[config] 运行时数据目录创建失败: {type(e).__name__}")


def _migrate_legacy_db(name: str) -> None:
    """把根目录遗留的 <name>（及 -wal/-shm 伴生文件）迁入 data/。
    仅默认路径（env 未显式配置）时调用；幂等：源不存在直接跳过，data/ 已有
    同名库则不覆盖（视为重启残留的旧库，以 data/ 现役库为准）；跨进程并发
    启动竞态吞异常，失败重试 3 次后放弃并 WARNING（不阻断启动，需人工迁移）。"""
    import time

    for suffix in ("", "-wal", "-shm"):
        legacy = PROJECT_ROOT / (name + suffix)
        if not legacy.is_file():
            continue
        try:
            _DATA_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning(f"[config] WARNING: data/ 目录创建失败: {type(e).__name__}")
            return
        target = _DATA_DIR / (name + suffix)
        if target.exists():
            logger.warning(f"[config] WARNING: data/{name + suffix} 已存在，根目录遗留"
                           f"{name + suffix} 未迁移（保留 data/ 现役库，请人工核对）")
            continue
        moved = False
        for attempt in range(3):
            try:
                legacy.replace(target)
                moved = True
                break
            except OSError:
                time.sleep(0.2 * (attempt + 1))
        if moved:
            logger.info(f"[config] 已迁移运行时库: {name + suffix} → data/")
        else:
            logger.warning(f"[config] WARNING: 根目录 {name + suffix} 迁移失败（3 次重试），"
                           "请手动移动到 data/ 后重启")


# ---- Token 计量（按用户/任务/会话，SQLite 零依赖存储）----
USAGE_DB = os.environ.get("USAGE_DB", str(_DATA_DIR / "usage.db"))
USAGE_BACKEND = os.environ.get("USAGE_BACKEND", "sqlite").lower()
USAGE_DATABASE_URL = os.environ.get("USAGE_DATABASE_URL", "")
# 模型单价（元/百万 tokens）：JSON {"模型名": {"input": 输入单价, "output": 输出单价}}。
# 落账时按当时单价折算金额并固化；缺单价模型仅记 token 不折算；自建 vLLM 可配 0。
MODEL_PRICES = os.environ.get("MODEL_PRICES", "")
# v0.67 费用配额（人民币元，滚动 24h 软上限；0 = 关闭）。
USER_COST_QUOTA_24H = _env_num(
    "USER_COST_QUOTA_24H", 0.0, float, minimum=0.0)
GLOBAL_COST_QUOTA_24H = _env_num(
    "GLOBAL_COST_QUOTA_24H", 0.0, float, minimum=0.0)

# ---- 容量与限流（v0.67，PLAN 9.7）----
# 每用户/IP 每分钟请求上限；0 = 显式关闭（启动告警一次）。
API_RATE_LIMIT_PER_MINUTE = _env_num(
    "API_RATE_LIMIT_PER_MINUTE", 120, int, minimum=0)
CHAT_GLOBAL_CONCURRENCY = _env_num(
    "CHAT_GLOBAL_CONCURRENCY", 8, int, minimum=1)
CHAT_USER_CONCURRENCY = _env_num(
    "CHAT_USER_CONCURRENCY", 2, int, minimum=1)

# ---- 模型推理准入控制（PLAN 22.2）----
MODEL_ADMISSION_ENABLED = (
    os.environ.get("MODEL_ADMISSION_ENABLED", "true").strip().lower()
    not in ("0", "false", "no", "off"))
MODEL_INTERACTIVE_LIMIT = _env_num(
    "MODEL_INTERACTIVE_LIMIT", 32, int, minimum=1)
MODEL_BACKGROUND_LIMIT = _env_num(
    "MODEL_BACKGROUND_LIMIT", 8, int, minimum=0)
MODEL_TOTAL_INFLIGHT_LIMIT = _env_num(
    "MODEL_TOTAL_INFLIGHT_LIMIT", 32, int, minimum=1)
MODEL_BACKGROUND_MIN_RESERVE = _env_num(
    "MODEL_BACKGROUND_MIN_RESERVE", 2, int, minimum=0)
MODEL_ADMISSION_WAIT_TIMEOUT = _env_num(
    "MODEL_ADMISSION_WAIT_TIMEOUT", 30.0, float, minimum=0.0)
MODEL_ADMISSION_LEASE_TTL = _env_num(
    "MODEL_ADMISSION_LEASE_TTL", 60.0, float, minimum=1.0)
MODEL_ADMISSION_HEARTBEAT_INTERVAL = _env_num(
    "MODEL_ADMISSION_HEARTBEAT_INTERVAL", 15.0, float, minimum=0.1)

# ---- 容量指标与慢请求账本（PLAN 22.4）----
CAPACITY_SLOW_REQUEST_MS = _env_num(
    "CAPACITY_SLOW_REQUEST_MS", 10000, int, minimum=100)
CAPACITY_LOOP_SAMPLE_INTERVAL = _env_num(
    "CAPACITY_LOOP_SAMPLE_INTERVAL", 1.0, float, minimum=0.05)
CAPACITY_SCHED_ON_TIME_MS = _env_num(
    "CAPACITY_SCHED_ON_TIME_MS", 35000, int, minimum=100)
CAPACITY_SCRAPE_VLLM = os.environ.get(
    "CAPACITY_SCRAPE_VLLM", "false").strip().lower() in ("1", "true", "yes")
CAPACITY_VLLM_METRICS_URL = os.environ.get("CAPACITY_VLLM_METRICS_URL", "")
CAPACITY_VLLM_TIMEOUT = _env_num(
    "CAPACITY_VLLM_TIMEOUT", 2.0, float, minimum=0.1)
METRICS_SCRAPE_TOKEN = os.environ.get("METRICS_SCRAPE_TOKEN", "")

# ---- 领域包（Domain Pack）：通用内核 + 可插拔领域能力 ----
# 每个包是 packs/ 下的一个目录（pack.yaml + tools/ + skills/ + prompt.md），
# 禁用某个包后其工具/技能/提示词即从 Agent 消失，可整体替换。
PACKS_DIR = Path(os.environ.get("PACKS_DIR", str(PROJECT_ROOT / "packs"))).resolve()
# 逗号分隔的包名白名单；留空 = 加载全部可用包。运行时 enable/disable 为内存态，重启后以此为准。
ENABLED_PACKS = os.environ.get("ENABLED_PACKS", "")

# ---- 包可信签名（v0.13.0）----
# 配置后进入强制模式：只有带有效 HMAC 签名的包才会加载（未签名/篡改 → 整包不可用）。
# 留空 = 开放模式（POC 默认）：行为同旧版，仅在管理视图展示信任状态。
PACK_SIGNING_KEY = os.environ.get("PACK_SIGNING_KEY", "")

# ---- 包市场（7.3）：内置索引目录 + 可选远端索引 ----
# 索引目录存放对外分发的 <name>-<version>.zip 与同目录 .sha256 旁车，
# 与 packs/ 物理分离、不参与热扫描；唯一信任锚是消费方验签 + 审批。
PACK_MARKET_INDEX_DIR = os.environ.get(
    "PACK_MARKET_INDEX_DIR", str(_DATA_DIR / "packs_market"))
# 远端索引 JSON 地址；留空 = 仅用内置索引。配置后安装工具优先消费远端，
# 不可达/解析失败明确报错不回退（fail-closed）。默认仅 https。
PACK_MARKET_REMOTE_INDEX_URL = os.environ.get("PACK_MARKET_REMOTE_INDEX_URL", "")
# 兼容只提供明文 HTTP 的内网分发站：默认 false；显式开启后启动告警。
PACK_MARKET_ALLOW_INSECURE_HTTP = os.environ.get(
    "PACK_MARKET_ALLOW_INSECURE_HTTP", "false").lower() in ("1", "true", "yes")

# ---- 企业连接器（7.1）----
# 注册表目录：每个 *.json 描述一个连接器（type=http 出站 REST / type=mcp
# 独立 MCP Server）。示例默认 enabled=false，运维按需开启。
CONNECTORS_ENABLED = os.environ.get(
    "CONNECTORS_ENABLED", "true").lower() in ("1", "true", "yes")
CONNECTORS_DIR = Path(os.environ.get(
    "CONNECTORS_DIR", str(PROJECT_ROOT / "connectors")))
# 入站签名时间窗（秒）：X-PAP-Timestamp 与当前时间偏差超过该值即拒绝（防重放）
CONNECTOR_INBOUND_WINDOW = int(os.environ.get("CONNECTOR_INBOUND_WINDOW", "300"))
# 入站单轮对话超时（秒）：外部系统不能无限等待模型链路
CONNECTOR_INBOUND_TIMEOUT = float(os.environ.get("CONNECTOR_INBOUND_TIMEOUT", "60"))
# 出站 HTTP 默认超时（秒）；连接器可在 outbound.timeout 覆盖
CONNECTOR_TIMEOUT = float(os.environ.get("CONNECTOR_TIMEOUT", "5"))
# 入站请求体上限（字节）：签名校验与 JSON 解析之前先限长
CONNECTOR_MAX_BYTES = int(os.environ.get("CONNECTOR_MAX_BYTES", "65536"))

# ---- 会话与审批持久化（P2 无状态化：重启不丢、同机多进程可协作）----
# 对话记录（sessions.py）与审批记录（approval.py）共用一个 SQLite 库；
# WAL + busy_timeout 支持同机多进程共享同一库文件；跨机多节点须替换为 Postgres
# （SQLite 不适合网络共享存储）。
STATE_DB = os.environ.get("STATE_DB", str(_DATA_DIR / "state.db"))
STATE_BACKEND = os.environ.get("STATE_BACKEND", "sqlite").lower()
STATE_DATABASE_URL = os.environ.get("STATE_DATABASE_URL", "")
if "USAGE_DB" not in os.environ:
    _migrate_legacy_db("usage.db")
if "STATE_DB" not in os.environ:
    _migrate_legacy_db("state.db")
# 会话历史读取条数上限（展示/记录侧；模型上下文由 checkpointer 持有）
SESSION_MAX_HISTORY = int(os.environ.get("SESSION_MAX_HISTORY", "20"))

# ---- Checkpointer（会话/审批中断现场持久化）----
# memory：进程内存（重启即丢）；postgres：PostgreSQL 持久化（生产推荐）。
# ⚠️ postgres 模式仅支持 Linux/macOS 部署：psycopg 异步模式与 Windows 的
#    ProactorEventLoop 不兼容（而 MCP stdio 子进程在 Windows 又依赖 Proactor），
#    Windows 开发机请保持 memory 模式，postgres 模式到 Docker 机器上启用。
CHECKPOINTER = os.environ.get("CHECKPOINTER", "memory").lower()
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/agent_poc")

# ---- 22.5 生产拓扑与 PG 连接预算（默认与历史硬编码一致） ----
PG_POOL_MIN_SIZE = _env_num("PG_POOL_MIN_SIZE", 1, int, minimum=0)
PG_POOL_MAX_SIZE = _env_num("PG_POOL_MAX_SIZE", 8, int, minimum=1)
PG_POOL_TIMEOUT = _env_finite("PG_POOL_TIMEOUT", 5.0, float, minimum=0.1)
PG_CHECKPOINTER_POOL_MIN = _env_num("PG_CHECKPOINTER_POOL_MIN", 1, int, minimum=0)
PG_CHECKPOINTER_POOL_MAX = _env_num("PG_CHECKPOINTER_POOL_MAX", 8, int, minimum=1)
PG_ADMIN_CONN_RESERVE = _env_num("PG_ADMIN_CONN_RESERVE", 4, int, minimum=0)
PG_CONNECTION_UTILIZATION_CAP = _env_finite("PG_CONNECTION_UTILIZATION_CAP", 0.8, float, minimum=0.1)
MULTI_NODE_MODE = os.environ.get("MULTI_NODE_MODE", "false").strip().lower() in ("1", "true", "yes", "on")
SHARED_STORAGE_ROOT = os.environ.get("SHARED_STORAGE_ROOT", "")
EXPECTED_SHARED_VOLUME_ID = os.environ.get("EXPECTED_SHARED_VOLUME_ID", "")

# ---- 审批异步化（v0.35.0，spec approval-async）----
# pending 审批保留期：审批人可能数小时甚至数天后才处理，120 秒是「等待协程
# 存活期」而非「审批人思考期」，两者语义分开。到期由 cleanup_stale 置 expired。
APPROVAL_TTL = float(os.environ.get("APPROVAL_TTL", str(7 * 24 * 3600)))
# 后台 resume 单次墙钟上限：一次「把批准决议带进图并跑完」的预算。
APPROVAL_RESUME_TIMEOUT = float(os.environ.get("APPROVAL_RESUME_TIMEOUT", "120"))
# 后台 worker 轮询间隔（秒）。决议端点会主动唤醒，此值只是兜底上限。
APPROVAL_WORKER_INTERVAL = float(os.environ.get("APPROVAL_WORKER_INTERVAL", "30"))
# 多节点部署时，纯 API 节点可关闭调度选主；默认参与。
SCHEDULER_ENABLED = os.environ.get(
    "SCHEDULER_ENABLED", "true").lower() in ("1", "true", "yes")
# 单实例调度执行并发上限（v0.76 / PLAN 10.6）：每个节点同时执行的定时
# 触发与上传事件作业数；超出的作业在内存排队，不额外占数据库连接。
SCHEDULER_MAX_CONCURRENT = _env_num(
    "SCHEDULER_MAX_CONCURRENT", 2, int, minimum=1)
# 调度失败外发告警（v0.84 / PLAN 17.3）：空 = 关闭；连续失败达阈值才外发一次，
# 同一调度在 WINDOW_SECONDS 内去重（0 = 不去重）；TIMEOUT 为单次 POST 超时。
SCHEDULER_ALERT_WEBHOOK = os.environ.get("SCHEDULER_ALERT_WEBHOOK", "").strip()
SCHEDULER_ALERT_THRESHOLD = _env_finite(
    "SCHEDULER_ALERT_THRESHOLD", 3, int, minimum=1)
SCHEDULER_ALERT_WINDOW_SECONDS = _env_finite(
    "SCHEDULER_ALERT_WINDOW_SECONDS", 3600, int, minimum=0)
SCHEDULER_ALERT_TIMEOUT = _env_finite(
    "SCHEDULER_ALERT_TIMEOUT", 5.0, float, minimum=0.5)
SCHEDULER_ALERT_HEADERS = os.environ.get("SCHEDULER_ALERT_HEADERS", "")

# ---- API 认证与多用户（v0.14.0，设计见 AUTH_DESIGN.md）----
# 默认值联动运行模式（v0.17.6）：Mock 模式（MOCK_LLM=true）= 开发者模式，
# 默认免登录直接进入；真实 LLM 模式默认要求登录（生产链路必须认证）。
# 显式设置 AUTH_ENABLED 可覆盖默认（如真实模式本地调试想免登录：
# AUTH_ENABLED=false）。认证开启后所有 /api/* 须持有效凭据（pak-/pat-）。
AUTH_ENABLED = os.environ.get(
    "AUTH_ENABLED", "false" if MOCK_LLM else "true").lower() in ("1", "true", "yes")
# 认证模式下用户表为空时，以此为用户名创建首个 admin 并打印一次性 Key
AUTH_BOOTSTRAP_ADMIN = os.environ.get("AUTH_BOOTSTRAP_ADMIN", "")
# 账号密码登录（v0.15.0）签发的 pat- 令牌有效期（小时）
AUTH_TOKEN_TTL_HOURS = float(os.environ.get("AUTH_TOKEN_TTL_HOURS", "12"))
# 登录 Cookie（v0.17.37 P0-2）Secure 标志：HTTPS 部署置 true，Cookie 仅经
# 加密通道发送；默认 false（本地/内网 http 部署可用）。
AUTH_COOKIE_SECURE = os.environ.get(
    "AUTH_COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
# SSO 钩子（v0.16.0）：反向代理身份头模式。配置后（如 X-Forwarded-User），
# 请求带该头即信任其用户名（认证由上游企业网关/IdP 完成），角色仍查本地用户表。
# ⚠️ v0.17.4（安全审计 F2）：身份头必须配合 AUTH_PROXY_ALLOWED_IPS 受信代理
#    白名单一起使用——仅来源 IP 在白名单内的请求才信任身份头，否则忽略并
#    fail-closed（任何人直连 Agent 端口都无法伪造身份头冒充他人）。
#    代理需负责剥离客户端自报的同名头。
AUTH_IDENTITY_HEADER = os.environ.get("AUTH_IDENTITY_HEADER", "")
# 受信反向代理来源 IP 白名单（逗号分隔，支持单个 IP 或 CIDR，如
# "127.0.0.1,10.0.0.0/8"）。留空 = 不信任任何身份头（fail-closed 默认）。
# 仅配置了 AUTH_IDENTITY_HEADER 且来源命中此白名单时，SSO 身份头才生效。
AUTH_PROXY_ALLOWED_IPS = os.environ.get("AUTH_PROXY_ALLOWED_IPS", "")
# SSO 部门头（v0.17.11，PLAN 6.1）：可选。配置后受信代理可经该头透传用户部门
# （如 X-Forwarded-Department），头值优先于本地用户表（IdP 是部门信息的权威源）；
# 未配置 / 头缺失时使用本地表 department 字段。同样受 AUTH_PROXY_ALLOWED_IPS 保护。
AUTH_IDENTITY_DEPARTMENT_HEADER = os.environ.get("AUTH_IDENTITY_DEPARTMENT_HEADER", "")

# ---- 企业目录服务直连（v0.27.0，PLAN 7.2）----
# 与 SSO 身份头是两条并行通道：有反向代理的现场用 AUTH_IDENTITY_HEADER，
# 没有网关的现场用 LDAP simple bind 直接校验域账号口令。
# 本地密码永远优先（break-glass + 目录不可达时本地管理员仍能登录）。
LDAP_ENABLED = os.environ.get(
    "LDAP_ENABLED", "false").lower() in ("1", "true", "yes")
# ldap://host:389 或 ldaps://host:636；scheme 白名单在 server/ldap_auth.py 校验
LDAP_SERVER_URL = os.environ.get("LDAP_SERVER_URL", "")
LDAP_BASE_DN = os.environ.get("LDAP_BASE_DN", "")
# 只读服务账号（需要搜索权限）；留空 = 匿名绑定后搜索（多数 AD 不允许）
LDAP_BIND_DN = os.environ.get("LDAP_BIND_DN", "")
LDAP_BIND_PASSWORD = os.environ.get("LDAP_BIND_PASSWORD", "")
LDAP_USERNAME_ATTR = os.environ.get("LDAP_USERNAME_ATTR", "sAMAccountName")
# 留空 = (<username_attr>={username})；自定义时必须包含 {username} 占位符，
# 否则视为未启用（fail-closed，防止配置笔误变成全量匹配）
LDAP_USER_FILTER = os.environ.get("LDAP_USER_FILTER", "")
LDAP_DEPARTMENT_ATTR = os.environ.get("LDAP_DEPARTMENT_ATTR", "department")
# 批量同步的搜索过滤；留空 = (&(objectClass=person)(<username_attr>=*))
LDAP_SYNC_FILTER = os.environ.get("LDAP_SYNC_FILTER", "")
# 目录首次登录自动建档时的默认角色（只接受 user/approver/admin）
LDAP_DEFAULT_ROLE = os.environ.get("LDAP_DEFAULT_ROLE", "user")
LDAP_AUTO_PROVISION = os.environ.get(
    "LDAP_AUTO_PROVISION", "true").lower() in ("1", "true", "yes")
LDAP_TIMEOUT = float(os.environ.get("LDAP_TIMEOUT", "5"))
# ldaps:// 证书校验；自签证书的测试环境可临时关闭，生产必须为 true
LDAP_TLS_VALIDATE = os.environ.get(
    "LDAP_TLS_VALIDATE", "true").lower() in ("1", "true", "yes")
LDAP_SYNC_LIMIT = int(os.environ.get("LDAP_SYNC_LIMIT", "500"))

SYSTEM_PROMPT = os.environ.get(
    "SYSTEM_PROMPT",
    "你是组织的智能助手。你可以使用提供的工具来回答问题，"
    "涉及计算、时间、文件内容时优先调用工具，不要编造结果。回答使用简体中文。",
)

# 文档上传指引（v0.17.7）：与 SYSTEM_PROMPT 分开定义、由 agent 装配时无条件
# 追加——用户自定义 SYSTEM_PROMPT 环境变量也不会丢失这段能力说明
UPLOAD_PROMPT = (
    "\n\n## 文档上传\n"
    "用户可通过前端 📎 按钮上传文档（存放在 uploads/ 下、按用户域分目录）：\n"
    "- 先用 list_uploaded_docs 查看已上传文档清单，再用 read_text_file 按"
    "清单给出的逻辑路径（uploads/<域>/<文件名>）读取内容进行分析；\n"
    "- 分析/总结严格基于文档实际内容，不要编造；\n"
    "- 用户要求时，可基于文档内容创建自定义工具、技能或领域包"
    "（工具代码中的路径、字段、参数名以文档实际内容为准）。\n"
    "- 用户也可上传技能包 zip（📦，含 SKILL.md + references/ 等多文件）："
    "服务端会直接安全解包挂载到 skills/<技能名>/ 目录并立即可发现；"
    "导入成功后你应读取 skills/<技能名>/ 下的文件了解该技能内容。\n"
    "- 需要给用户交付文件（如按格式整理后的文稿）时，用 save_output_file 保存"
    "（Word 文档传 as_docx=true 并以 .docx 命名，会自动套用公文版式），"
    "并在最终回复中附上工具返回的下载链接（/api/files/<域>/<文件名>）。\n"
    "- 与用户交流时只使用逻辑路径（skills/…、packs/…、custom_tools/…、"
    "custom_tools_personal/…、uploads/…、outputs/…），绝不提及服务器文件系统的绝对路径"
    "（如盘符/用户目录/项目部署位置）——部署布局属于内部信息。"
)

# 知识库问答约束（v0.17.25，PLAN 2.2）：多库协作规则 + 防编造约束。
# 由 agent 装配进系统提示词（system_prompt_static），与 UPLOAD_PROMPT 同模式。
WORKFLOW_PROMPT = (
    "\n\n## 已启用流程执行\n"
    "- 用户提出具体业务事项（如采购申请、报销、审批、入职办理）时，先用"
    " list_orchestrations 查找已启用流程；存在匹配定义时必须用"
    " run_orchestration 发起一次实例，不要用自由对话或生成文档替代流程执行。\n"
    "- 发起前核对定义声明的参数：缺必填参数时先向用户询问，不要编造。\n"
    "- 含人工节点的流程发起后由各角色在待办/对话中处理（同意/驳回/已完成）；"
    "不得替用户确认、审批或伪造处理结果。\n"
    "- 用户上传了申请单、发票、证明等材料并要求发起流程时，把对应"
    " uploads/<域>/<文件名> 放进 run_orchestration 的 attachments 参数；"
    "附件是审核人看到材料的唯一途径，不能只在 task 或 params 里写文件名。\n"
    "- 汇报已发起的流程时只说明当前步骤、处理人和任务号，不要罗列后续步骤，"
    "也不要要求用户补充或审核尚未产生的材料；后续内容由流程推进时再提示。\n"
    "- 用户只是咨询制度内容或流程规定时直接回答，不要发起实例。\n"
)

KB_QA_PROMPT = (
    "\n\n## 知识库问答规范\n"
    "- 存在多个知识库检索工具时，按问题涉及的领域分别调用各库的检索工具，"
    "综合各库结果作答，并把各库出处合并列出；某个库未检索到时也要如实说明"
    "（如「HR 知识库中未找到相关规定」），不要因为一个库有结果就跳过其他库。\n"
    "- 回答中的制度条文必须来自检索工具返回的内容，出处必须使用检索结果给出的"
    "文档名与章节；检索不到时如实告知用户，不得编造或虚构条文、出处。\n"
    "- 工具返回中可能附带 <kb-citations> 标签包裹的结构化数据，那是给系统"
    "处理用的：不要在回复中复述该标签或其中的 JSON，出处展示由系统自动完成，"
    "你只需正常作答。\n"
    "- 与用户交流时引用知识库条文使用【来源：文档名 · 章节】行提及，"
    "不要自行构造链接或路径。"
)

UI_CARD_PROMPT = (
    "\n\n## 对话内结构化卡片规范\n"
    "- 当查询/汇总结果适合用关键指标、明细表、分类柱状对比呈现，或需要用户"
    "补齐少量查询参数时，调用内置工具 render_ui_card 生成卡片，不要把大段"
    "Markdown 表格直接铺在正文里。已有审批卡或知识库出处卡时，不要重复造卡。\n"
    "- 卡片中的数字与事实必须来自工具或检索结果，不得编造。\n"
    "- 每次调用生成 1 张卡片（type/title 必填，可选 note），四类示例：\n"
    '  1) {"type":"stat_group","title":"费用概览","items":[{"label":"总额","value":1200,"unit":"元"}]}\n'
    '  2) {"type":"table","title":"部门明细","columns":["部门","金额"],"rows":[["研发",800]]}\n'
    '  3) {"type":"bar_chart","title":"月度对比","unit":"万元","items":[{"label":"1月","value":12}]}\n'
    '  4) {"type":"form","title":"补充条件","fields":[{"name":"dept","label":"部门","type":"select","required":true,"options":["研发","市场"]}]}\n'
    "- 表单字段 type 限 text/number/select/textarea；form 用户提交后会作为一条"
    "普通用户消息发回对话，按新的用户指令继续处理即可。\n"
    "- 工具返回的 <pap-ui-card> 标签由系统自动渲染卡片，严禁你在回复正文中"
    "自行输出 <pap-ui-card> 标签或其中的 JSON，只需用一两句话简要总结即可。"
)

APPROVAL_TRIGGER_PROMPT = (
    "\n\n## 危险操作与平台审批纪律\n"
    "- 本平台的「审批」指平台审批工单与工具中断审批流，由审批人统一处理，不是对话里的口头答应。\n"
    "- 用户要求删除或清理文件等危险操作时，直接调用对应工具提交审批申请；调用工具只是发起申请，不会在未获批准时执行。\n"
    "- 用户要求先核对内容再操作时，可先读取文件，核对后应立即调用对应危险工具提交申请，不要停在口头确认或反复追问是否执行。\n"
    "- 即使指令中带有「测试驳回」「暂不处理审批」等预期或说明文字，也只能由平台审批人真实决议决定结果；模型不得代批、代拒或代替用户宣布结果。\n"
    "- 尚未发起审批申请或审批被驳回时，如实说明「尚未提交审批」或「审批未通过、操作未执行」。"
)

# ============ PLAN 8.5：记忆 LLM 判重 ============
# 判重模型：默认复用主模型，可配更便宜的小模型
MEMORY_DEDUP_MODEL = os.environ.get("MEMORY_DEDUP_MODEL", MODEL_NAME)
# 单次检测候选对上限（超出截断，控制成本）
MEMORY_LLM_DEDUP_MAX_PAIRS = int(os.environ.get("MEMORY_LLM_DEDUP_MAX_PAIRS", "10"))
# 单次判定超时（秒），超时按 uncertain 处理
MEMORY_DEDUP_TIMEOUT = float(os.environ.get("MEMORY_DEDUP_TIMEOUT", "10"))

"""系统错误日志（PLAN 6.9，spec：docs/specs/6.9-error-log.md）。

设计要点：
- 统一文件日志：按日切文件 `logs/pap-YYYYMMDD.log`（追加写，保留 N 天），
  后台运行（Start-Process -WindowStyle Hidden）时日志不再丢失；
- 全局异常处理器：未处理异常完整栈写日志，HTTP 只回 request_id（不泄露栈）；
- 审计联动：达到 LOG_AUDIT_LEVEL（默认 CRITICAL）的记录同步写 audit_log；
- 查询：`query()` 读按日文件，支持最低级别/时间窗/关键字/分页；
- 配置运行时读取（config.LOG_*），测试逐用例把 LOG_DIR 指到 tmp。

不引入 ELK/Loki，不做脱敏引擎：调用方不得把口令、Key、Cookie 写进日志消息。
"""
import contextvars
import logging
import re
import secrets
import sys
import threading
import time
import traceback
from collections import deque
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.responses import JSONResponse

from . import config

logger = logging.getLogger(__name__)

# 文件行格式与解析正则同源：改 formatter 必须同步改 _LINE_RE
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] [%(request_id)s] %(message)s"
_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) (\w+) "
    r"\[([^\]]*)\] \[([^\]]*)\] ?(.*)$")
_FILE_RE = re.compile(r"^pap-(\d{8})\.log$")

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "pap_request_id", default="-")

_handlers: list[logging.Handler] = []
_setup_lock = threading.Lock()
_write_lock = threading.Lock()
# setup() 下调过级别的第三方 logger -> 原级别（shutdown 时还原，保证测试隔离）
_level_overrides: dict[str, int] = {}


def _level_value(name: str, default: int) -> int:
    value = logging.getLevelName((name or "").strip().upper())
    return value if isinstance(value, int) else default


def current_request_id() -> str:
    return _request_id.get() or "-"


class _RequestIdFilter(logging.Filter):
    """把请求上下文里的 request_id 注入记录；显式 extra 优先（异常处理器用）。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            record.request_id = current_request_id()
        return True


class DailyFileHandler(logging.Handler):
    """按 record.created 的日期写 `pap-YYYYMMDD.log`，跨日换文件并清理过期。"""

    def __init__(self, directory: Path, retention_days: int = 7) -> None:
        super().__init__()
        self.directory = Path(directory)
        self.retention_days = max(1, int(retention_days or 7))
        self._day = ""
        self._stream = None

    def path_for(self, ts: float) -> Path:
        return self.directory / f"pap-{datetime.fromtimestamp(ts):%Y%m%d}.log"

    def _close_stream(self) -> None:
        if self._stream is not None:
            with suppress(OSError):
                self._stream.close()
        self._stream = None

    def _prune(self, now: float) -> None:
        """删除早于保留窗口的按日文件（窗口含当天）。"""
        cutoff = (datetime.fromtimestamp(now).date()
                  - timedelta(days=self.retention_days - 1))
        for p in self.directory.glob("pap-*.log"):
            m = _FILE_RE.match(p.name)
            if not m:
                continue
            try:
                day = datetime.strptime(m.group(1), "%Y%m%d").date()
            except ValueError:
                continue
            if day < cutoff:
                with suppress(OSError):
                    p.unlink()

    def _open_for(self, ts: float) -> None:
        day = datetime.fromtimestamp(ts).strftime("%Y%m%d")
        if day == self._day and self._stream is not None:
            return
        self._close_stream()
        self.directory.mkdir(parents=True, exist_ok=True)
        self._stream = open(self.path_for(ts), "a", encoding="utf-8",
                            errors="replace")
        self._day = day
        self._prune(ts)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            with _write_lock:
                self._open_for(record.created)
                self._stream.write(msg + "\n")
                self._stream.flush()
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        with _write_lock:
            self._close_stream()
        super().close()


class _AuditHandler(logging.Handler):
    """达到阈值级别（默认 CRITICAL）的记录同步写 audit_log。"""

    def __init__(self) -> None:
        super().__init__(level=_level_value(config.LOG_AUDIT_LEVEL,
                                            logging.CRITICAL))
        self._local = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._local, "busy", False):
            return
        self._local.busy = True
        try:
            from . import audit, auth, usage

            actor = getattr(record, "pap_actor", "") or usage.current_user.get()
            role = getattr(record, "pap_role", "") or auth.current_role()
            try:
                text = record.getMessage()
            except Exception:
                text = str(record.msg)
            if record.exc_info:
                text += "\n" + "".join(
                    traceback.format_exception(*record.exc_info))
            # audit.detail 上限 200 字：保留尾部（最内层帧信息量最大）
            target = getattr(record, "pap_target", "") or record.name
            audit.log(actor, role, "系统错误", target=target,
                      detail=text[-200:])
        except Exception:
            # 审计写入失败不能反过来打断日志链路
            pass
        finally:
            self._local.busy = False


def _detach() -> None:
    root = logging.getLogger()
    for handler in list(_handlers):
        with suppress(Exception):
            root.removeHandler(handler)
        with suppress(Exception):
            handler.close()
    _handlers.clear()
    for name, level in list(_level_overrides.items()):
        with suppress(Exception):
            logging.getLogger(name).setLevel(level)
    _level_overrides.clear()


def setup() -> Path | None:
    """幂等装配 root logger：先摘旧 handler 再按当前配置重建。

    返回按日文件路径（未启用文件日志或目录不可写时返回 None）。
    目录创建失败只告警不阻断启动（日志不能拖垮服务）。
    """
    with _setup_lock:
        _detach()
        root = logging.getLogger()
        level = _level_value(config.LOG_LEVEL, logging.INFO)
        root.setLevel(level)
        # 第三方 HTTP 客户端的 INFO 会把文件日志淹没（每次请求都打），压到 WARNING
        for name in ("httpx", "httpcore", "urllib3", "asyncio", "multipart"):
            with suppress(Exception):
                if name not in _level_overrides:
                    _level_overrides[name] = logging.getLogger(name).level
                logging.getLogger(name).setLevel(logging.WARNING)
        fmt = logging.Formatter(LOG_FORMAT)
        rid_filter = _RequestIdFilter()

        path: Path | None = None
        if config.LOG_FILE_ENABLED:
            file_handler: DailyFileHandler | None = None
            try:
                file_handler = DailyFileHandler(
                    config.LOG_DIR, config.LOG_RETENTION_DAYS)
            except OSError as e:
                logger.warning("[errorlog] 日志目录不可用，仅保留控制台输出"
                               f"（{type(e).__name__}）")
            if file_handler is not None:
                file_handler.setLevel(level)
                file_handler.setFormatter(fmt)
                file_handler.addFilter(rid_filter)
                root.addHandler(file_handler)
                _handlers.append(file_handler)
                path = file_handler.path_for(time.time())

        # 控制台只留 WARNING 及以上：保持既有噪声水平（INFO 只进文件）
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(logging.WARNING)
        console.setFormatter(fmt)
        console.addFilter(rid_filter)
        root.addHandler(console)
        _handlers.append(console)

        audit_handler = _AuditHandler()
        audit_handler.addFilter(rid_filter)
        root.addHandler(audit_handler)
        _handlers.append(audit_handler)
        return path


def shutdown() -> None:
    """摘除并关闭本模块 handler（测试与优雅退出用）。"""
    with _setup_lock:
        _detach()


def install(app) -> None:
    """挂请求 ID 中间件与全局异常处理器（须在 app 启动前调用）。"""

    @app.middleware("http")
    async def errorlog_request_id(request, call_next):
        rid = (request.headers.get("X-Request-Id")
               or secrets.token_hex(8))[:64]
        request.state.request_id = rid
        token = _request_id.set(rid)
        try:
            return await call_next(request)
        finally:
            _request_id.reset(token)

    async def _handle_uncaught(request, exc):
        rid = getattr(request.state, "request_id", "") or "-"
        user = getattr(request.state, "user", None) or {}
        extra = {
            "request_id": rid,
            "pap_actor": user.get("username", "") if isinstance(user, dict) else "",
            "pap_role": user.get("role", "") if isinstance(user, dict) else "",
            # 审计 target 用「方法 路径」比模块名更有定位价值（上限 200 字）
            "pap_target": f"{request.method} {request.url.path}"[:200],
        }
        logger.critical("未处理异常: %s %s（request_id=%s）",
                        request.method, request.url.path, rid,
                        exc_info=exc, extra=extra)
        return JSONResponse({"error": "internal error", "request_id": rid},
                            status_code=500)

    app.add_exception_handler(Exception, _handle_uncaught)


def _parse_ts(text: str) -> int | None:
    try:
        return int(datetime.strptime(text, "%Y-%m-%d %H:%M:%S,%f")
                   .timestamp() * 1000)
    except ValueError:
        return None


def _iter_files(directory: Path) -> list[Path]:
    files = [p for p in directory.glob("pap-*.log") if _FILE_RE.match(p.name)]
    return sorted(files, key=lambda p: p.name, reverse=True)


def _read_records(path: Path, max_lines: int) -> list[dict]:
    """读取单个日志文件的末 max_lines 行，续行（traceback）并入上一条记录。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = deque(f, maxlen=max(1, max_lines))
    except OSError:
        return []
    records: list[dict] = []
    for raw in lines:
        line = raw.rstrip("\n")
        m = _LINE_RE.match(line)
        if m:
            ts = _parse_ts(m.group(1))
            records.append({
                "ts": ts if ts is not None else 0,
                "level": m.group(2).upper(),
                "logger": m.group(3),
                "request_id": m.group(4),
                "message": m.group(5),
                "file": path.name,
            })
        elif records:
            records[-1]["message"] += "\n" + line
    return records


def query(level: str = "", since_ms: int = 0, until_ms: int = 0,
          keyword: str = "", page: int = 1, size: int = 50) -> dict:
    """查询按日日志文件（时间倒序分页）。level 语义为「最低级别」。"""
    page = max(int(page or 1), 1)
    size = min(max(int(size or 50), 1), 200)
    min_level = _level_value(level, 0) if level else 0
    since_ms = int(since_ms or 0)
    until_ms = int(until_ms or 0)
    needle = (keyword or "").strip().casefold()
    max_chars = max(200, int(config.LOG_MAX_ITEM_CHARS or 8000))

    directory = Path(config.LOG_DIR)
    files = _iter_files(directory) if directory.is_dir() else []
    matched: list[dict] = []
    for path in files:
        for rec in _read_records(path, config.LOG_MAX_QUERY_LINES):
            if min_level and _level_value(rec["level"], 0) < min_level:
                continue
            if since_ms and rec["ts"] < since_ms:
                continue
            if until_ms and rec["ts"] > until_ms:
                continue
            if needle and needle not in rec["message"].casefold():
                continue
            matched.append(rec)

    matched.sort(key=lambda r: r["ts"], reverse=True)
    total = len(matched)
    start = (page - 1) * size
    items = []
    for rec in matched[start:start + size]:
        item = dict(rec)
        if len(item["message"]) > max_chars:
            item["message"] = item["message"][:max_chars] + "\n…（已截断）"
        items.append(item)
    return {
        "total": total,
        "page": page,
        "size": size,
        "items": items,
        "files": [{"name": p.name, "size": p.stat().st_size,
                   "modified": int(p.stat().st_mtime * 1000)} for p in files],
    }

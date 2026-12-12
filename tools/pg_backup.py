"""PostgreSQL 逻辑备份工具（v0.61）。

设计边界：
- 只做单实例逻辑备份，同一备份集内不跨 host:port；
- manifest 不记录连接串、主机、用户名或密码；
- 备份目录默认在工作区外，防止模型通过 read_text_file 读取 dump；
- dump 先写 staging，校验和与 manifest 完成后原子改名。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping
from urllib.parse import unquote, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

logger = logging.getLogger(__name__)

FORMAT = "pap-pg-backup/1"
ROLE_ORDER = ("state", "usage", "checkpointer")
_DB_NAME_RE = re.compile(r"[^0-9A-Za-z_.-]+")
_VERSION_RE = re.compile(r"(\d+)(?:\.(\d+))?")


class BackupError(RuntimeError):
    """备份不可继续，调用方应直接失败而不是降级。"""


@dataclass(frozen=True)
class Target:
    database: str
    roles: tuple[str, ...]
    url: str = field(repr=False, compare=False)

    @property
    def host(self) -> str:
        return _url_parts(self.url)[0]

    @property
    def port(self) -> int:
        return _url_parts(self.url)[1]


@dataclass(frozen=True)
class _Client:
    kind: str
    path: str
    container: str = ""


def _url_parts(url: str) -> tuple[str, int, str]:
    try:
        parts = urlsplit(url or "")
        port = parts.port or 5432
    except ValueError as e:
        raise BackupError("PostgreSQL 连接串格式非法") from e
    if parts.scheme not in ("postgres", "postgresql"):
        raise BackupError("仅支持 postgresql:// 连接串")
    if not parts.hostname:
        raise BackupError("PostgreSQL 连接串缺少主机")
    database = unquote(parts.path.lstrip("/")).strip()
    if not database or "/" in database:
        raise BackupError("PostgreSQL 连接串缺少数据库名")
    return parts.hostname, port, database


def _roles_key(roles: Iterable[str]) -> tuple[str, ...]:
    values = set(roles)
    return tuple(r for r in ROLE_ORDER if r in values)


def _targets_from_pairs(pairs: Iterable[tuple[str, str]]) -> list[Target]:
    by_key: dict[tuple[str, int, str], tuple[set[str], str]] = {}
    for role, url in pairs:
        host, port, database = _url_parts(url)
        key = (host, port, database)
        if key in by_key:
            by_key[key][0].add(role)
        else:
            by_key[key] = ({role}, url)
    instances = {(host, port) for host, port, _ in by_key}
    if len(instances) > 1:
        raise BackupError(
            "备份集涉及多个 PostgreSQL 实例；请按实例拆分备份，"
            "v0.61 不伪造跨实例一致性")
    result = [
        Target(database=database, roles=_roles_key(roles), url=url)
        for (_, _, database), (roles, url) in by_key.items()
    ]
    result.sort(key=lambda t: (_url_parts(t.url)[0], _url_parts(t.url)[1],
                               t.database))
    return result


def resolve_targets(env: Mapping[str, str] | None = None) -> list[Target]:
    """按当前后端配置解析自动备份目标；相同数据库按 URL 去重。"""
    e = os.environ if env is None else env
    pairs: list[tuple[str, str]] = []
    if (e.get("STATE_BACKEND", "sqlite") or "sqlite").lower() == "postgres":
        url = e.get("STATE_DATABASE_URL") or e.get("DATABASE_URL") or ""
        if not url:
            raise BackupError("STATE_BACKEND=postgres 但未配置 STATE_DATABASE_URL")
        pairs.append(("state", url))
    if (e.get("USAGE_BACKEND", "sqlite") or "sqlite").lower() == "postgres":
        url = e.get("USAGE_DATABASE_URL") or e.get("DATABASE_URL") or ""
        if not url:
            raise BackupError("USAGE_BACKEND=postgres 但未配置 USAGE_DATABASE_URL")
        pairs.append(("usage", url))
    if (e.get("CHECKPOINTER", "memory") or "memory").lower() == "postgres":
        url = e.get("DATABASE_URL") or e.get("STATE_DATABASE_URL") or ""
        if not url:
            raise BackupError("CHECKPOINTER=postgres 但未配置 DATABASE_URL")
        pairs.append(("checkpointer", url))
    return _targets_from_pairs(pairs)


def resolve_role_targets(roles: Iterable[str],
                         env: Mapping[str, str] | None = None) -> list[Target]:
    """CLI 显式 --target 使用：不要求 backend 开关，但要求对应 URL 存在。"""
    e = os.environ if env is None else env
    pairs: list[tuple[str, str]] = []
    for role in roles:
        if role not in ROLE_ORDER:
            raise BackupError(f"未知备份角色：{role}")
        upper = role.upper()
        url = (e.get(f"STATE_DATABASE_URL") if role == "state" else
               e.get(f"USAGE_DATABASE_URL") if role == "usage" else
               e.get("DATABASE_URL")) or e.get("DATABASE_URL") or ""
        if not url:
            raise BackupError(f"角色 {role} 缺少 {upper}_DATABASE_URL")
        pairs.append((role, url))
    return _targets_from_pairs(pairs)


def resolve_targets_file(path: str | Path,
                         env: Mapping[str, str] | None = None) -> list[Target]:
    """从受保护 JSON 文件读取 role -> URL，避免 URL 进入 argv。

    文件格式：``{"state": "postgresql://...", "usage": "..."}``。
    默认拒绝位于 TOOL_WORKSPACE 内的文件，避免模型读取凭据。
    """
    target_file = Path(path).expanduser().resolve()
    e = os.environ if env is None else env
    allow_workspace = (
        e.get("PAP_RESTORE_ALLOW_WORKSPACE_TARGETS", "").lower()
        in ("1", "true", "yes")
    )
    try:
        from server import config
        workspace = Path(config.TOOL_WORKSPACE).resolve()
    except Exception:  # noqa: BLE001
        workspace = Path.cwd().resolve()
    if not allow_workspace and (target_file == workspace or
                                target_file.is_relative_to(workspace)):
        raise BackupError(
            "targets 文件位于 TOOL_WORKSPACE 内；请移到工作区外，"
            "或显式设置 PAP_RESTORE_ALLOW_WORKSPACE_TARGETS=1")
    try:
        payload = json.loads(target_file.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise BackupError("targets 文件不可读或不是合法 JSON") from e
    if not isinstance(payload, dict) or not payload:
        raise BackupError("targets 文件必须是 role -> URL 对象")
    pairs: list[tuple[str, str]] = []
    for role, url in payload.items():
        if role not in ROLE_ORDER or not isinstance(url, str) or not url:
            raise BackupError("targets 文件包含未知角色或空 URL")
        pairs.append((role, url))
    return _targets_from_pairs(pairs)


def _parse_major(version: str) -> int | None:
    m = _VERSION_RE.search(str(version or ""))
    return int(m.group(1)) if m else None


def ensure_client_compatible(client_version: str, server_version: str) -> None:
    """pg_dump/pg_restore 主版本不得低于源服务器/备份版本。"""
    client = _parse_major(client_version)
    server = _parse_major(server_version)
    if client is None or server is None:
        raise BackupError("无法确定 PostgreSQL 客户端或服务器版本")
    if client < server:
        raise BackupError(
            f"PostgreSQL 客户端版本过低（client={client}, server={server}）")


def _query_value(url: str, key: str) -> str:
    try:
        query = urlsplit(url).query
    except ValueError:
        return ""
    for part in query.split("&"):
        k, _, v = part.partition("=")
        if unquote(k) == key:
            return unquote(v)
    return ""


def _connection_env(target: Target) -> dict[str, str]:
    parts = urlsplit(target.url)
    _, port, database = _url_parts(target.url)
    env = {
        "PGHOST": parts.hostname or "",
        "PGPORT": str(port),
        "PGDATABASE": database,
    }
    if parts.username:
        env["PGUSER"] = unquote(parts.username)
    if parts.password is not None:
        env["PGPASSWORD"] = unquote(parts.password)
    sslmode = _query_value(target.url, "sslmode")
    if sslmode:
        env["PGSSLMODE"] = sslmode
    return {k: v for k, v in env.items() if v}


def build_dump_argv(target: Target) -> list[str]:
    """不含密码的连接参数；密码只经子进程环境传递。"""
    return [
        "pg_dump", "--format=custom", "--no-owner", "--no-privileges",
        "--dbname", target.database,
    ]


def build_dump_env(target: Target) -> dict[str, str]:
    return _connection_env(target)


def build_restore_argv(target: Target) -> list[str]:
    return [
        "pg_restore", "--exit-on-error", "--single-transaction", "--no-owner",
        "--no-privileges", "--dbname", target.database,
    ]


def build_restore_env(target: Target) -> dict[str, str]:
    return _connection_env(target)


def _safe_secrets(targets: Iterable[Target]) -> set[str]:
    secrets: set[str] = set()
    for target in targets:
        secret = urlsplit(target.url).password
        if secret:
            secrets.add(unquote(secret))
        secrets.add(target.url)
    return {s for s in secrets if s}


def _sanitize(text: str, secrets: Iterable[str]) -> str:
    out = str(text or "")
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        out = out.replace(secret, "***")
    return out


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dump_filename(database: str) -> str:
    safe = _DB_NAME_RE.sub("_", database).strip("._") or "database"
    return f"{safe}.dump"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: object) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _validate_backup_dir(backup_dir: Path) -> Path:
    directory = Path(backup_dir).expanduser().resolve()
    try:
        from server import config
        workspace = Path(config.TOOL_WORKSPACE).resolve()
        allowed = bool(config.BACKUP_ALLOW_WORKSPACE)
    except Exception:  # noqa: BLE001 - 独立 CLI 也应有明确边界
        workspace = Path.cwd().resolve()
        allowed = False
    if not allowed and (directory == workspace or
                        directory.is_relative_to(workspace)):
        raise BackupError(
            "BACKUP_DIR 位于 TOOL_WORKSPACE 内；备份含业务数据，"
            "请移到工作区外，或显式设置 BACKUP_ALLOW_WORKSPACE=1")
    return directory


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # Windows 上 os.kill(pid, 0) 会调用 TerminateProcess，不可用于探活。
        import ctypes
        synchronize = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _lock_is_stale(lock: Path, now: datetime) -> bool:
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
        pid = int(data.get("pid", 0))
        created = _parse_utc(data.get("created_at"))
    except Exception:  # noqa: BLE001
        return True
    if created is None or now - created > timedelta(minutes=60):
        return True
    return not _pid_alive(pid)


def _acquire_lock(directory: Path, now: datetime) -> Path:
    lock = directory / ".backup.lock"
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_is_stale(lock, now):
                try:
                    lock.unlink()
                except OSError:
                    pass
                continue
            raise BackupError("已有备份进程运行；请等待其结束或清理过期锁")
        try:
            payload = json.dumps(
                {"pid": os.getpid(), "created_at": _iso_utc(now)},
                ensure_ascii=False)
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        return lock
    raise BackupError("无法获取备份锁")


def _release_lock(lock: Path) -> None:
    try:
        lock.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("[pg_backup] 释放锁失败: %s", type(e).__name__)


def _remove_staging(directory: Path) -> None:
    for path in directory.glob(".staging-*"):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                path.unlink()
            except OSError:
                pass


def _container_engine() -> str:
    configured = os.environ.get("PAP_PG_ENGINE", "").strip()
    if configured:
        return configured
    if shutil.which("kiri"):
        return "kiri"
    if shutil.which("docker"):
        return "docker"
    return ""


def _container_names(engine: str) -> list[str]:
    try:
        proc = subprocess.run(
            [engine, "ps", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=10, check=False)
        if proc.returncode == 0:
            return [line.strip() for line in proc.stdout.splitlines()
                    if line.strip()]
    except Exception:  # noqa: BLE001
        pass
    try:
        proc = subprocess.run([engine, "ps"], capture_output=True,
                              text=True, timeout=10, check=False)
        names: list[str] = []
        for line in proc.stdout.splitlines()[1:]:
            cols = line.split()
            if cols:
                names.append(cols[-1] if cols[0].isdigit() else cols[0])
        return names
    except Exception:  # noqa: BLE001
        return []


def _client(kind: str, *, allow_container: bool = True) -> _Client:
    env_name = "PG_DUMP_BIN" if kind == "pg_dump" else "PG_RESTORE_BIN"
    explicit = os.environ.get(env_name, "").strip()
    if explicit:
        parts = shlex.split(explicit)
        return _Client("host", parts[0] if parts else explicit)
    found = shutil.which(kind)
    if found:
        return _Client("host", found)
    if allow_container:
        engine = _container_engine()
        configured = os.environ.get("PAP_PG_CONTAINER", "").strip()
        if engine:
            candidates = [configured] if configured else [
                "poc-postgres", "pap-replica-pg"]
            names = set(_container_names(engine))
            for name in candidates:
                if name and name in names:
                    return _Client("container", engine, name)
    raise BackupError(
        f"未找到 {kind}：请安装 PostgreSQL 客户端，或设置 "
        "PG_DUMP_BIN/PG_RESTORE_BIN/PAP_PG_CONTAINER")


def _client_version(client: _Client, kind: str) -> str:
    if client.kind == "host":
        argv = [client.path, "--version"]
    else:
        argv = [client.path, "exec", client.container, kind, "--version"]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=15, check=False)
    except Exception as e:  # noqa: BLE001
        raise BackupError(
            f"无法执行 {kind} --version：{type(e).__name__}") from e
    text = (proc.stdout or "") + " " + (proc.stderr or "")
    version = _VERSION_RE.search(text)
    if proc.returncode != 0 or not version:
        raise BackupError(f"无法确定 {kind} 版本")
    return version.group(0)


def _server_version(target: Target) -> str:
    try:
        import psycopg
        with psycopg.connect(target.url, connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute("SHOW server_version")
                row = cur.fetchone()
                if row:
                    return str(row[0])
    except Exception as e:  # noqa: BLE001
        raise BackupError(
            f"无法读取 PostgreSQL 服务器版本：{type(e).__name__}") from e
    raise BackupError("无法读取 PostgreSQL 服务器版本")


def _inspect_database(target: Target) -> dict:
    try:
        import psycopg
        with psycopg.connect(target.url, connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT table_schema, table_name, column_name, data_type,"
                    " is_nullable, column_default"
                    " FROM information_schema.columns"
                    " WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
                    " ORDER BY table_schema, table_name, ordinal_position")
                rows = [tuple(str(v) for v in row) for row in cur.fetchall()]
                schema = hashlib.sha256(
                    json.dumps(rows, ensure_ascii=False,
                               separators=(",", ":")).encode("utf-8")
                ).hexdigest()
                tables = {(r[0], r[1]) for r in rows}
                table_count = len({r[1] for r in rows})
                counts: dict[str, int] = {}
                for table in ("messages", "session_meta", "approvals",
                              "checkpoints"):
                    if ("public", table) not in tables:
                        continue
                    cur.execute(f'SELECT COUNT(*) FROM "{table}"')
                    counts[table] = int(cur.fetchone()[0])
        return {"schema_sha256": schema, "table_count": table_count,
                "source_row_counts": counts}
    except Exception as e:  # noqa: BLE001
        raise BackupError(
            f"无法读取数据库 schema：{type(e).__name__}") from e


def _container_env(target: Target) -> dict[str, str]:
    env = build_dump_env(target)
    env["PGHOST"] = os.environ.get("PAP_PG_CONTAINER_HOST", "127.0.0.1")
    env["PGPORT"] = os.environ.get("PAP_PG_CONTAINER_PORT", "5432")
    return env


def _container_exec_env(env: Mapping[str, str]) -> list[str]:
    """只把变量名交给容器，值经父进程环境继承，不进入 argv。"""
    names = ("PGHOST", "PGPORT", "PGUSER", "PGDATABASE",
             "PGPASSWORD", "PGSSLMODE")
    args: list[str] = []
    for name in names:
        if env.get(name):
            args.extend(["-e", name])
    return args


def _run_dump(target: Target, dest: Path) -> None:
    client = _client("pg_dump")
    server_version = _server_version(target)
    ensure_client_compatible(_client_version(client, "pg_dump"), server_version)
    argv = build_dump_argv(target)
    env = {**os.environ, **build_dump_env(target)}
    if client.kind == "container":
        env.update(_container_env(target))
        prefix = [client.path, "exec", "-i", *_container_exec_env(env)]
        argv = [*prefix, client.container, *argv]
    else:
        argv[0] = client.path
    try:
        with dest.open("wb") as handle:
            proc = subprocess.run(argv, env=env, stdout=handle,
                                  stderr=subprocess.PIPE, check=False)
    except Exception as e:  # noqa: BLE001
        raise BackupError(f"pg_dump 启动失败：{type(e).__name__}") from e
    if proc.returncode != 0:
        err = _sanitize(proc.stderr.decode("utf-8", "replace")[-2000:],
                        _safe_secrets([target]))
        raise BackupError(f"pg_dump 失败（exit={proc.returncode}）：{err}")


def _manifest_entry(target: Target, dump_path: Path, digest: str,
                    metadata: dict) -> dict:
    return {
        "name": target.database,
        "roles": list(target.roles),
        "dump": dump_path.name,
        "sha256": digest,
        "bytes": dump_path.stat().st_size,
        "schema_sha256": metadata.get("schema_sha256", ""),
        "table_count": int(metadata.get("table_count", 0)),
        "source_row_counts": metadata.get("source_row_counts", {}),
    }


def load_manifest(set_dir: str | Path) -> dict:
    """读取并校验 manifest 的顶层形状与相对路径。"""
    directory = Path(set_dir)
    path = directory / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise BackupError("manifest.json 缺失或损坏") from e
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("manifest 格式不受支持")
    entries = manifest.get("databases")
    if not isinstance(entries, list) or not entries:
        raise BackupError("manifest 未包含数据库清单")
    for entry in entries:
        if not isinstance(entry, dict):
            raise BackupError("manifest 数据库条目损坏")
        if not str(entry.get("name") or "").strip():
            raise BackupError("manifest 缺少数据库名")
        dump = str(entry.get("dump") or "")
        if (not dump or Path(dump).is_absolute() or Path(dump).name != dump
                or "/" in dump or "\\" in dump or dump in (".", "..")):
            raise BackupError("manifest dump 路径非法")
        if not str(entry.get("sha256") or ""):
            raise BackupError("manifest 缺少校验和")
    return manifest


def verify_set_files(set_dir: str | Path,
                     manifest: dict | None = None) -> dict:
    directory = Path(set_dir)
    data = load_manifest(directory) if manifest is None else manifest
    for entry in data["databases"]:
        dump = directory / str(entry["dump"])
        if not dump.is_file():
            raise BackupError(f"备份文件缺失：{entry['dump']}")
        if dump.stat().st_size != int(entry.get("bytes", -1)):
            raise BackupError(f"备份文件大小不符：{entry['dump']}")
        digest = _sha256_file(dump)
        if digest != str(entry["sha256"]):
            raise BackupError(f"备份文件校验和不符：{entry['dump']}")
    return data


def _write_manifest(set_dir: Path, manifest: dict) -> None:
    (set_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")


def _backup_id(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def backup(backup_dir: str | Path, targets: list[Target], *,
           now: datetime | None = None,
           dump_runner: Callable[[Target, Path], None] | None = None,
           version_provider: Callable[[Target], str] | None = None,
           verify: bool = False,
           retention_days: int = 14,
           min_keep: int = 3) -> Path:
    """创建一份完整备份集并返回正式目录。"""
    directory = _validate_backup_dir(Path(backup_dir))
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    if not targets:
        raise BackupError("没有可备份的 PostgreSQL 数据库")
    moment = (now or _utc_now()).astimezone(timezone.utc)
    backup_id = _backup_id(moment)
    final_dir = directory / f"pap-pg-{backup_id}"
    staging = directory / f".staging-{backup_id}"
    lock = _acquire_lock(directory, moment)
    secrets = _safe_secrets(targets)
    try:
        _remove_staging(directory)
        if final_dir.exists():
            raise BackupError(f"备份集已存在：{final_dir.name}")
        staging.mkdir()
        entries: list[dict] = []
        client_version = ""
        server_version = ""
        for target in targets:
            dump_path = staging / _dump_filename(target.database)
            if dump_runner is None:
                client = _client("pg_dump")
                client_version = _client_version(client, "pg_dump")
                server_version = _server_version(target)
                ensure_client_compatible(client_version, server_version)
                _run_dump(target, dump_path)
                metadata = _inspect_database(target)
            else:
                dump_runner(target, dump_path)
                metadata = {"schema_sha256": "", "table_count": 0,
                            "source_row_counts": {}}
            if not dump_path.is_file():
                raise BackupError(f"dump 未生成：{dump_path.name}")
            digest = _sha256_file(dump_path)
            (staging / f"{dump_path.name}.sha256").write_text(
                digest + "\n", encoding="utf-8")
            entries.append(_manifest_entry(target, dump_path, digest, metadata))
            if version_provider is not None:
                server_version = version_provider(target)
                if dump_runner is None:
                    ensure_client_compatible(client_version, server_version)
                else:
                    client_version = client_version or server_version
        manifest = {
            "format": FORMAT,
            "backup_id": backup_id,
            "created_at": _iso_utc(moment),
            "server_version": server_version,
            "pg_dump_version": client_version or server_version,
            "databases": entries,
            "verification": {"status": "pending", "verified_at": None},
        }
        _write_manifest(staging, manifest)
        if verify:
            from tools import pg_restore
            maintenance = os.environ.get(
                "PAP_RESTORE_MAINTENANCE_DATABASE_URL", "")
            if not maintenance:
                raise BackupError(
                    "--verify 需要 PAP_RESTORE_MAINTENANCE_DATABASE_URL")
            pg_restore.verify_only(
                staging, targets,
                maintenance_url=maintenance,
                restore_runner=None)
        os.replace(staging, final_dir)
        try:
            apply_retention(directory, retention_days=retention_days,
                            min_keep=min_keep, now=moment)
        except Exception as e:  # noqa: BLE001 - 保留清理不影响本次成功
            logger.warning("[pg_backup] 保留清理失败: %s", type(e).__name__)
        return final_dir
    except BackupError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(staging, ignore_errors=True)
        raise BackupError(
            f"备份失败（{type(e).__name__}）：{_sanitize(str(e), secrets)}"
        ) from e
    finally:
        _release_lock(lock)


def _set_sort_key(path: Path) -> datetime:
    try:
        manifest = load_manifest(path)
        return _parse_utc(manifest.get("created_at")) or datetime.min.replace(
            tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return datetime.min.replace(tzinfo=timezone.utc)


def apply_retention(backup_dir: str | Path, *, retention_days: int = 14,
                    min_keep: int = 3, now: datetime | None = None) -> list[Path]:
    """按保留策略删除过期集合；返回实际删除的目录。"""
    directory = Path(backup_dir)
    if not directory.is_dir():
        return []
    moment = (now or _utc_now()).astimezone(timezone.utc)
    cutoff = moment - timedelta(days=max(0, int(retention_days)))
    records: list[tuple[Path, dict, datetime, bool, datetime]] = []
    for path in directory.glob("pap-pg-*"):
        if not path.is_dir():
            continue
        try:
            manifest = verify_set_files(path)
        except Exception:  # noqa: BLE001 - 不完整集合交给运维排查
            continue
        created = _parse_utc(manifest.get("created_at"))
        if created is None:
            continue
        verification = manifest.get("verification") or {}
        verified = verification.get("status") == "passed"
        verified_at = _parse_utc(verification.get("verified_at")) or created
        records.append((path, manifest, created, verified, verified_at))
    if not records:
        return []
    records.sort(key=lambda r: r[2], reverse=True)
    newest = records[0][0]
    verified_records = [r for r in records if r[3]]
    newest_verified = verified_records[0][0] if verified_records else None
    keep: set[Path] = {newest}
    if newest_verified is not None:
        keep.add(newest_verified)
    for path, _, created, _, _ in records:
        if created >= cutoff:
            keep.add(path)
    kept_verified = sum(1 for r in records if r[3] and r[0] in keep)
    for path, _, _, verified, _ in records:
        if kept_verified >= max(0, int(min_keep)):
            break
        if verified and path not in keep:
            keep.add(path)
            kept_verified += 1
    removed: list[Path] = []
    for path, _, _, _, _ in records:
        if path in keep or not path.is_dir():
            continue
        try:
            shutil.rmtree(path)
            removed.append(path)
        except OSError as e:
            logger.warning("[pg_backup] 删除过期备份失败 %s: %s",
                           path.name, type(e).__name__)
    return removed


def iter_sets(backup_dir: str | Path) -> list[Path]:
    directory = Path(backup_dir)
    if not directory.is_dir():
        return []
    return sorted((p for p in directory.glob("pap-pg-*") if p.is_dir()),
                  key=_set_sort_key, reverse=True)


def latest_verified_set(backup_dir: str | Path) -> tuple[Path, dict] | None:
    """返回最新一份通过完整性校验且 verification.status=passed 的集合。"""
    candidates: list[tuple[datetime, Path, dict]] = []
    for path in iter_sets(backup_dir):
        try:
            manifest = verify_set_files(path)
        except Exception:  # noqa: BLE001
            continue
        verification = manifest.get("verification") or {}
        if verification.get("status") != "passed":
            continue
        created = (_parse_utc(verification.get("verified_at"))
                   or _parse_utc(manifest.get("created_at")))
        if created is None:
            continue
        candidates.append((created, path, manifest))
    if not candidates:
        return None
    _, path, manifest = max(candidates, key=lambda item: item[0])
    return path, manifest


def _json_result(set_dir: Path, started: float) -> dict:
    manifest = load_manifest(set_dir)
    return {
        "backup_dir": str(set_dir),
        "backup_id": manifest.get("backup_id"),
        "databases": [d.get("name") for d in manifest.get("databases", [])],
        "bytes": sum(int(d.get("bytes", 0))
                     for d in manifest.get("databases", [])),
        "elapsed_ms": int((time.time() - started) * 1000),
        "verification": (manifest.get("verification") or {}).get("status"),
    }


def main(argv: list[str] | None = None) -> int:
    try:
        from server import config as server_config
        default_retention = int(server_config.BACKUP_RETENTION_DAYS)
        default_min_keep = int(server_config.BACKUP_MIN_KEEP)
    except Exception:  # noqa: BLE001 - CLI 仍可按内置默认值运行
        server_config = None
        default_retention, default_min_keep = 14, 3
    parser = argparse.ArgumentParser(
        description="PAP PostgreSQL 逻辑备份（pg_dump custom format）")
    parser.add_argument("--backup-dir", default="")
    parser.add_argument("--target", action="append", default=[],
                        choices=list(ROLE_ORDER))
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--retention-days", type=int, default=default_retention)
    parser.add_argument("--min-keep", type=int, default=default_min_keep)
    args = parser.parse_args(argv)
    started = time.time()
    try:
        targets = (resolve_role_targets(args.target) if args.target
                   else resolve_targets())
        if args.backup_dir:
            directory = Path(args.backup_dir)
        else:
            if server_config is None:
                raise BackupError("无法加载默认 BACKUP_DIR")
            directory = Path(server_config.BACKUP_DIR)
        set_dir = backup(
            directory, targets, verify=args.verify,
            retention_days=args.retention_days, min_keep=args.min_keep)
        result = _json_result(set_dir, started)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(f"备份完成：{result['backup_dir']}")
            print(f"数据库：{', '.join(result['databases'])}"
                  f" · {result['bytes']} bytes · {result['elapsed_ms']} ms")
            print(f"校验状态：{result['verification']}")
        return 0
    except BackupError as e:
        print(f"备份失败：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

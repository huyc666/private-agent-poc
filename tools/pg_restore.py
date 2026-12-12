"""PostgreSQL 逻辑恢复与临时库校验（v0.61）。

恢复只接受空目标库；临时库校验使用 `pap_verify_*` 前缀，失败时清理
所有由本工具创建的临时库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import pg_backup


class RestoreError(RuntimeError):
    """恢复不可继续，调用方必须失败而不是尝试覆盖。"""


def build_restore_argv(target: pg_backup.Target) -> list[str]:
    return pg_backup.build_restore_argv(target)


def build_restore_env(target: pg_backup.Target) -> dict[str, str]:
    return pg_backup.build_restore_env(target)


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def drop_temp_database(conn, name: str) -> None:
    """只允许删除本工具创建的 pap_verify_* 临时库。"""
    if not str(name).startswith("pap_verify_"):
        return
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {_quote_ident(name)} WITH (FORCE)")


def ensure_empty_target(conn, database: str) -> None:
    """允许空 public，拒绝任何用户 schema 中的用户对象。"""
    query = """
        SELECT n.nspname, c.relname, c.relkind::text
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND n.nspname NOT LIKE 'pg_temp_%'
           AND n.nspname NOT LIKE 'pg_toast_temp_%'
           AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
        UNION ALL
        SELECT n.nspname, p.proname, 'f'
          FROM pg_proc p
          JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND n.nspname NOT LIKE 'pg_temp_%'
        UNION ALL
        SELECT n.nspname, t.typname, 't'
          FROM pg_type t
          JOIN pg_namespace n ON n.oid = t.typnamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND n.nspname NOT LIKE 'pg_temp_%'
        UNION ALL
        SELECT 'public', extname, 'e'
          FROM pg_extension
         WHERE extname <> 'plpgsql'
    """
    with conn.cursor() as cur:
        cur.execute(query)
        rows = cur.fetchall()
    if rows:
        raise RestoreError(
            f"目标数据库 {database} 非空；v0.61 只恢复到空库，不自动 --clean")


def _default_connect(url: str):
    import psycopg
    return psycopg.connect(url, autocommit=True)


def _restore_with_client(target: pg_backup.Target, dump_path: Path,
                         dest_db: str, *, client=None) -> None:
    client = client or pg_backup._client("pg_restore")
    if client.kind == "host":
        argv = [
            client.path, "--exit-on-error", "--single-transaction",
            "--no-owner", "--no-privileges", "--dbname", dest_db,
        ]
        env = {**os.environ, **pg_backup.build_restore_env(target)}
    else:
        env = {**os.environ, **pg_backup._container_env(target)}
        env["PGDATABASE"] = dest_db
        prefix = [client.path, "exec", "-i",
                  *pg_backup._container_exec_env(env)]
        argv = [*prefix, client.container, "pg_restore",
                "--exit-on-error", "--single-transaction", "--no-owner",
                "--no-privileges", "--dbname", dest_db]
    try:
        with dump_path.open("rb") as handle:
            proc = subprocess.run(argv, env=env, stdin=handle,
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, check=False)
    except Exception as e:  # noqa: BLE001
        raise RestoreError(
            f"pg_restore 启动失败：{type(e).__name__}") from e
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace")[-2000:]
        err = pg_backup._sanitize(err, pg_backup._safe_secrets([target]))
        raise RestoreError(
            f"pg_restore 失败（exit={proc.returncode}）：{err}")


def _manifest_entries(manifest: dict) -> dict[str, dict]:
    return {str(item["name"]): item for item in manifest["databases"]}


def _resolve_target_entries(entries: dict[str, dict],
                            targets: list[pg_backup.Target]) -> list[dict]:
    """把恢复目标映射到备份条目。

    目标库允许改名：单库备份集直接映射；多库时优先按库名，
    其次仅在角色能唯一匹配时映射，避免把 A 库恢复进 B 库。
    """
    expected = set(entries)
    actual = {t.database for t in targets}
    if expected == actual:
        return [entries[t.database] for t in targets]
    if len(entries) == 1 and len(targets) == 1:
        return [next(iter(entries.values()))]
    unused = dict(entries)
    resolved: list[dict] = []
    for target in targets:
        roles = set(target.roles)
        candidates = [
            (name, entry) for name, entry in unused.items()
            if roles & set(entry.get("roles") or [])
        ]
        if len(candidates) != 1:
            break
        name, entry = candidates[0]
        unused.pop(name)
        resolved.append(entry)
    if len(resolved) == len(targets) and not unused:
        return resolved
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    detail = []
    if missing:
        detail.append("缺少 " + ", ".join(missing))
    if extra:
        detail.append("多出 " + ", ".join(extra))
    if not detail:
        detail.append("目标角色无法唯一对应备份数据库")
    raise RestoreError("恢复目标与备份集不匹配：" + "；".join(detail))


def restore_set(set_dir: str | Path, targets: list[pg_backup.Target], *,
                connect: Callable[[str], object] | None = None,
                restore_runner: Callable[[pg_backup.Target, Path, str], None]
                | None = None) -> None:
    """校验备份集后恢复到空目标库。"""
    directory = Path(set_dir)
    try:
        manifest = pg_backup.verify_set_files(directory)
    except pg_backup.BackupError as e:
        raise RestoreError(str(e)) from e
    entries = _manifest_entries(manifest)
    resolved = _resolve_target_entries(entries, targets)
    connector = connect or _default_connect
    runner = restore_runner
    if runner is None:
        _ensure_restore_client(manifest)
    # 先验证全部目标库，避免多库恢复到一半才发现后一个库非空。
    for target in targets:
        conn = connector(target.url)
        try:
            ensure_empty_target(conn, target.database)
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    for target, entry in zip(targets, resolved):
        if runner is not None:
            runner(target, directory, target.database)
            continue
        dump_path = directory / str(entry["dump"])
        _restore_with_client(target, dump_path, target.database)


def _temp_database_name(set_dir: Path, target: pg_backup.Target) -> str:
    role = target.roles[0] if target.roles else "db"
    role = re.sub(r"[^0-9A-Za-z_]+", "_", role)[:20] or "db"
    digest = hashlib.sha256(
        f"{set_dir.name}:{target.database}:{role}".encode("utf-8")
    ).hexdigest()[:12]
    return f"pap_verify_{digest}_{role}"


def _replace_database(url: str, database: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/" + database,
                       parts.query, parts.fragment))


def _mark_verification(set_dir: Path, status: str,
                       detail: str = "") -> None:
    path = set_dir / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["verification"] = {
            "status": status,
            "verified_at": (datetime.now(timezone.utc).isoformat()
                            .replace("+00:00", "Z") if status == "passed"
                            else None),
            "detail": detail,
        }
        path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
    except Exception:  # noqa: BLE001 - 状态回写失败不改写原始恢复结果
        pass


def _verify_restored_schema(target: pg_backup.Target, temp_name: str,
                            expected: dict) -> None:
    expected_hash = str(expected.get("schema_sha256") or "")
    if not expected_hash:
        return
    temp_target = pg_backup.Target(
        database=temp_name,
        roles=target.roles,
        url=_replace_database(target.url, temp_name),
    )
    actual = pg_backup._inspect_database(temp_target)
    if actual.get("schema_sha256") != expected_hash:
        raise RestoreError("恢复后 schema 指纹不一致")


def _ensure_restore_client(manifest: dict) -> None:
    """pg_restore 主版本不得低于备份集记录的 pg_dump 版本。"""
    expected = str(manifest.get("pg_dump_version") or
                   manifest.get("server_version") or "")
    if not expected:
        raise RestoreError("备份集缺少 PostgreSQL 版本信息")
    try:
        client = pg_backup._client("pg_restore")
        actual = pg_backup._client_version(client, "pg_restore")
        pg_backup.ensure_client_compatible(actual, expected)
    except pg_backup.BackupError as e:
        raise RestoreError(str(e)) from e


def verify_only(set_dir: str | Path, targets: list[pg_backup.Target], *,
                connect: Callable[[str], object] | None = None,
                maintenance_url: str,
                restore_runner: Callable[[pg_backup.Target, Path, str], None]
                | None = None) -> dict:
    """恢复到临时库并校验；无论成功失败都清理本工具创建的临时库。"""
    directory = Path(set_dir)
    try:
        manifest = pg_backup.verify_set_files(directory)
    except pg_backup.BackupError as e:
        raise RestoreError(str(e)) from e
    entries = _manifest_entries(manifest)
    resolved = _resolve_target_entries(entries, targets)
    if not maintenance_url:
        raise RestoreError("临时库校验缺少维护库连接")
    connector = connect or _default_connect
    created: list[str] = []
    runner = restore_runner
    if runner is None:
        _ensure_restore_client(manifest)
    conn = connector(maintenance_url)
    try:
        for target in targets:
            name = _temp_database_name(directory, target)
            try:
                with conn.cursor() as cur:
                    cur.execute(f"CREATE DATABASE {_quote_ident(name)}")
            except Exception as e:  # noqa: BLE001
                raise RestoreError(
                    f"创建临时库失败：{type(e).__name__}") from e
            created.append(name)
        for target, name, entry in zip(targets, created, resolved):
            if runner is not None:
                runner(target, directory, name)
            else:
                dump = directory / str(entry["dump"])
                _restore_with_client(target, dump, name)
                _verify_restored_schema(target, name, entry)
        _mark_verification(directory, "passed")
        return {"status": "passed", "databases": [t.database for t in targets]}
    except Exception as e:  # noqa: BLE001
        _mark_verification(directory, "failed", type(e).__name__)
        if isinstance(e, RestoreError):
            raise
        raise RestoreError(
            f"临时库校验失败：{type(e).__name__}") from e
    finally:
        for name in created:
            try:
                drop_temp_database(conn, name)
            except Exception:  # noqa: BLE001
                pass
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _role_url(role: str, env: dict[str, str] | None = None) -> str:
    e = os.environ if env is None else env
    upper = role.upper()
    candidates = [
        e.get(f"PAP_RESTORE_{upper}_DATABASE_URL", ""),
        e.get(f"{upper}_DATABASE_URL", ""),
    ]
    if role == "checkpointer":
        candidates.append(e.get("DATABASE_URL", ""))
    candidates.append(e.get("DATABASE_URL", ""))
    for url in candidates:
        if url:
            return url
    raise RestoreError(f"角色 {role} 缺少恢复连接串")


def resolve_restore_targets(roles: list[str], env: dict[str, str] | None = None
                            ) -> list[pg_backup.Target]:
    """恢复专用环境变量优先，避免把 URL 放进命令行。"""
    e = os.environ if env is None else env
    pairs = [(role, _role_url(role, e)) for role in roles]
    return pg_backup._targets_from_pairs(pairs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PAP PostgreSQL 恢复")
    parser.add_argument("--set", required=True, dest="set_dir")
    parser.add_argument("--target", action="append", default=[],
                        choices=list(pg_backup.ROLE_ORDER))
    parser.add_argument("--targets-file", default="")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.targets_file:
            targets = pg_backup.resolve_targets_file(args.targets_file)
        else:
            targets = resolve_restore_targets(args.target or ["state"])
        if args.verify_only:
            maintenance = os.environ.get(
                "PAP_RESTORE_MAINTENANCE_DATABASE_URL", "")
            if not maintenance:
                raise RestoreError(
                    "临时库校验需要 PAP_RESTORE_MAINTENANCE_DATABASE_URL")
            result = verify_only(
                args.set_dir, targets, maintenance_url=maintenance)
            print(json.dumps(result, ensure_ascii=False))
        else:
            restore_set(args.set_dir, targets)
            print(f"恢复完成：{args.set_dir}")
        return 0
    except (RestoreError, pg_backup.BackupError) as e:
        print(f"恢复失败：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""v0.61 PostgreSQL 备份/恢复红测试。

本文件在实现前先落契约：AC1-AC9 与守护用例。测试通过注入假 dump/restore
执行器避免依赖真实 PostgreSQL；AC6 的真实恢复用例仅在 RUN_PG_TESTS=1 时跑。
"""
import hashlib
import importlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from server import config, preflight, tools_builtin

_TEST_SECRET = "s3cret"


def _module(name: str):
    try:
        return importlib.import_module(name)
    except Exception as e:  # noqa: BLE001 - 红测试需要把缺失模块变成用例失败
        pytest.fail(f"{name} 尚未实现：{type(e).__name__}: {e}")


@pytest.fixture
def backup_mod():
    return _module("tools.pg_backup")


@pytest.fixture
def restore_mod():
    return _module("tools.pg_restore")


def _targets(backup_mod, secret: str = _TEST_SECRET):
    url = f"postgresql://u:{secret}@db:5432/agent_poc"
    env = {
        "STATE_BACKEND": "postgres",
        "USAGE_BACKEND": "postgres",
        "CHECKPOINTER": "postgres",
        "STATE_DATABASE_URL": url,
        "USAGE_DATABASE_URL": url,
        "DATABASE_URL": url,
    }
    return backup_mod.resolve_targets(env)


def _target_for(backup_mod, database: str, role: str = "state"):
    env = {
        f"{role.upper()}_BACKEND": "postgres",
        f"{role.upper()}_DATABASE_URL":
            f"postgresql://u:{_TEST_SECRET}@db:5432/{database}",
    }
    return backup_mod.resolve_targets(env)[0]


def _write_set(root: Path, backup_id: str, *, verified: bool,
               created_at: datetime, verified_at: datetime | None = None,
               databases: list[str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    d = root / f"pap-pg-{backup_id}"
    d.mkdir()
    dbs = databases or ["agent_poc"]
    entries = []
    for db in dbs:
        payload = f"dump-{backup_id}-{db}".encode()
        (d / f"{db}.dump").write_bytes(payload)
        (d / f"{db}.dump.sha256").write_text(
            hashlib.sha256(payload).hexdigest(), encoding="utf-8")
        entries.append({
            "name": db,
            "roles": ["state"],
            "dump": f"{db}.dump",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "bytes": len(payload),
            "schema_sha256": "schema",
            "table_count": 1,
        })
    manifest = {
        "format": "pap-pg-backup/1",
        "backup_id": backup_id,
        "created_at": created_at.isoformat().replace("+00:00", "Z"),
        "server_version": "16.16",
        "pg_dump_version": "16.16",
        "databases": entries,
        "verification": {
            "status": "passed" if verified else "pending",
            "verified_at": (
                (verified_at or created_at).isoformat().replace("+00:00", "Z")
                if verified else None
            ),
        },
    }
    (d / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return d


def _dump_runner(payload: bytes = b"PGDUMP"):
    def _run(target, dest: Path):
        dest.write_bytes(payload)
    return _run


# ---------------------------------------------------------------- AC1

def test_ac1_backup_roles_are_deduped_by_database_url(backup_mod):
    targets = _targets(backup_mod)
    assert len(targets) == 1
    assert {t.database for t in targets} == {"agent_poc"}
    assert set(targets[0].roles) == {"state", "usage", "checkpointer"}


# ---------------------------------------------------------------- AC2

def test_ac2_backup_set_is_atomic_and_checksummed(tmp_path, backup_mod):
    targets = _targets(backup_mod)
    now = datetime(2026, 12, 12, 20, 15, tzinfo=timezone.utc)
    set_dir = backup_mod.backup(
        tmp_path,
        targets,
        now=now,
        dump_runner=_dump_runner(b"hello-dump"),
        version_provider=lambda _t: "16.16",
    )
    assert set_dir.name == "pap-pg-20261212T201500Z"
    assert not (tmp_path / ".staging-20261212T201500Z").exists()
    assert not (tmp_path / ".backup.lock").exists()
    manifest = json.loads((set_dir / "manifest.json").read_text(encoding="utf-8"))
    entry = manifest["databases"][0]
    assert entry["dump"] == "agent_poc.dump"
    assert entry["sha256"] == hashlib.sha256(b"hello-dump").hexdigest()
    assert (set_dir / "agent_poc.dump").read_bytes() == b"hello-dump"
    assert (set_dir / "agent_poc.dump.sha256").read_text(
        encoding="utf-8").strip() == entry["sha256"]
    assert not list(tmp_path.glob("pap-pg-*/.staging-*"))


# ---------------------------------------------------------------- AC3

def test_ac3_failed_backup_removes_staging_and_lock(tmp_path, backup_mod):
    targets = _targets(backup_mod)
    now = datetime(2026, 12, 12, 20, 15, tzinfo=timezone.utc)

    def _fail(target, dest: Path):
        dest.write_bytes(b"partial")
        raise RuntimeError("dump failed")

    with pytest.raises(backup_mod.BackupError):
        backup_mod.backup(
            tmp_path, targets, now=now, dump_runner=_fail,
            version_provider=lambda _t: "16.16")
    assert not list(tmp_path.glob("pap-pg-*"))
    assert not list(tmp_path.glob(".staging-*"))
    assert not (tmp_path / ".backup.lock").exists()

    set_dir = backup_mod.backup(
        tmp_path, targets, now=now, dump_runner=_dump_runner(),
        version_provider=lambda _t: "16.16")
    assert set_dir.is_dir()


# ---------------------------------------------------------------- AC4

def test_ac4_retention_keeps_latest_and_minimum_sets(tmp_path, backup_mod):
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    specs = [
        ("20261101T000000Z", 30),
        ("20261120T000000Z", 25),
        ("20261128T000000Z", 20),
        ("20261205T000000Z", 15),
        ("20261211T000000Z", 10),
    ]
    for bid, age_days in specs:
        _write_set(tmp_path, bid, verified=True,
                   created_at=now - timedelta(days=age_days),
                   verified_at=now - timedelta(days=age_days))
    newest = _write_set(tmp_path, "20261212T115500Z", verified=False,
                        created_at=now - timedelta(minutes=5))
    newest_verified = _write_set(
        tmp_path, "20261212T100000Z", verified=True,
        created_at=now - timedelta(hours=2),
        verified_at=now - timedelta(hours=2))

    removed = backup_mod.apply_retention(
        tmp_path, retention_days=14, min_keep=3, now=now)

    assert {p.name for p in removed} >= {
        "pap-pg-20261101T000000Z", "pap-pg-20261120T000000Z"}
    assert newest.is_dir()
    assert newest_verified.is_dir()
    verified_left = [
        d for d in tmp_path.glob("pap-pg-*")
        if json.loads((d / "manifest.json").read_text(
            encoding="utf-8"))["verification"]["status"] == "passed"
    ]
    assert len(verified_left) >= 3


# ---------------------------------------------------------------- AC5

def test_ac5_restore_refuses_bad_checksum_and_nonempty_target(
        tmp_path, backup_mod, restore_mod):
    d = _write_set(tmp_path, "20261212T201500Z", verified=True,
                   created_at=datetime.now(timezone.utc))
    (d / "agent_poc.dump").write_bytes(b"tampered")
    with pytest.raises(restore_mod.RestoreError):
        restore_mod.restore_set(d, [])  # 校验失败时不得进入恢复

    class _Cursor:
        def __init__(self):
            self.calls = []

        def execute(self, sql, params=None):
            self.calls.append(sql)

        def fetchall(self):
            return [("public", "messages", "r")]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Conn:
        def cursor(self):
            return _Cursor()

    with pytest.raises(restore_mod.RestoreError):
        restore_mod.ensure_empty_target(_Conn(), "agent_poc")


# ---------------------------------------------------------------- AC6

@pytest.mark.skipif(
    os.environ.get("RUN_PG_TESTS") != "1" or not os.environ.get("PAP_TEST_PG_URL"),
    reason="需要 RUN_PG_TESTS=1 与 PAP_TEST_PG_URL")
def test_ac6_restore_to_empty_database_with_public_schema(tmp_path, backup_mod,
                                                         restore_mod):
    import psycopg
    import uuid

    maintenance_url = os.environ["PAP_TEST_PG_URL"]
    suffix = uuid.uuid4().hex[:8]
    source_db = f"pap_test_src_{suffix}"
    target_db = f"pap_test_dst_{suffix}"

    def _url_for(database: str) -> str:
        from urllib.parse import urlsplit, urlunsplit
        parts = urlsplit(maintenance_url)
        return urlunsplit((parts.scheme, parts.netloc, "/" + database,
                           parts.query, parts.fragment))

    with psycopg.connect(maintenance_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{source_db}"')
        conn.execute(f'CREATE DATABASE "{target_db}"')
    try:
        with psycopg.connect(_url_for(source_db)) as conn:
            conn.execute(
                "CREATE TABLE messages (id serial PRIMARY KEY, content text)")
            conn.execute("INSERT INTO messages (content) VALUES ('survives')")
            conn.commit()
        source = backup_mod.Target(
            database=source_db, roles=("state",), url=_url_for(source_db))
        target = backup_mod.Target(
            database=target_db, roles=("state",), url=_url_for(target_db))
        try:
            backup_mod._client("pg_dump")
            backup_mod._client("pg_restore")
        except backup_mod.BackupError as e:
            pytest.skip(f"未配置 pg_dump/pg_restore：{e}")
        set_dir = backup_mod.backup(tmp_path, [source])
        restore_mod.restore_set(set_dir, [target])
        with psycopg.connect(_url_for(target_db)) as conn:
            row = conn.execute("SELECT content FROM messages").fetchone()
        assert row[0] == "survives"
    finally:
        with psycopg.connect(maintenance_url, autocommit=True) as conn:
            for db in (target_db, source_db):
                conn.execute(
                    f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')


# ---------------------------------------------------------------- AC7

def test_ac7_verify_restore_drops_temp_database_on_failure(
        tmp_path, backup_mod, restore_mod):
    d = _write_set(tmp_path, "20261212T201500Z", verified=False,
                   created_at=datetime.now(timezone.utc),
                   databases=["one", "two"])
    calls: list[str] = []

    class _Cursor:
        def __init__(self):
            self.sql = ""

        def execute(self, sql, params=None):
            self.sql = sql
            calls.append(sql)

        def fetchall(self):
            return []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Conn:
        autocommit = True

        def cursor(self):
            return _Cursor()

    def _restore(target, set_dir, dest_db):
        if target.database == "two":
            raise RuntimeError("restore failed on second db")

    with pytest.raises(restore_mod.RestoreError):
        restore_mod.verify_only(
            d, [_target_for(backup_mod, "one"), _target_for(backup_mod, "two")],
            connect=lambda _url: _Conn(),
            maintenance_url=f"postgresql://u:{_TEST_SECRET}@db:5432/postgres",
            restore_runner=_restore,
        )
    assert sum("DROP DATABASE" in c for c in calls) == 2


# ---------------------------------------------------------------- AC8

def _manifest(root: Path, bid: str, *, verified: bool, verified_at: datetime):
    return _write_set(root, bid, verified=verified, created_at=verified_at,
                      verified_at=verified_at)


def test_ac8_preflight_requires_fresh_verified_backup(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path, raising=False)
    monkeypatch.setattr(config, "BACKUP_MAX_AGE_HOURS", 24, raising=False)
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "USAGE_BACKEND", "sqlite")
    monkeypatch.setattr(config, "CHECKPOINTER", "sqlite")

    assert preflight._check_backup_latest_verified(True)["status"] == "fail"

    _manifest(tmp_path, "20261211T000000Z", verified=True,
              verified_at=now - timedelta(days=2))
    assert preflight._check_backup_latest_verified(True)["status"] == "fail"

    _manifest(tmp_path, "20261212T000000Z", verified=True,
              verified_at=now - timedelta(hours=2))
    _manifest(tmp_path, "20261212T010000Z", verified=False,
              verified_at=now - timedelta(hours=1))
    assert preflight._check_backup_latest_verified(True)["status"] == "pass"

    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    monkeypatch.setattr(config, "USAGE_BACKEND", "sqlite")
    monkeypatch.setattr(config, "CHECKPOINTER", "memory")
    assert preflight._check_backup_latest_verified(True)["status"] == "skip"


# ---------------------------------------------------------------- AC9

def test_ac9_backup_and_restore_do_not_leak_credentials(
        tmp_path, backup_mod, restore_mod):
    targets = _targets(backup_mod)
    secret = _TEST_SECRET
    argv = backup_mod.build_dump_argv(targets[0])
    assert secret not in " ".join(argv)
    assert backup_mod.build_dump_env(targets[0])["PGPASSWORD"] == secret

    set_dir = backup_mod.backup(
        tmp_path, targets,
        now=datetime(2026, 12, 12, 20, 15, tzinfo=timezone.utc),
        dump_runner=_dump_runner(), version_provider=lambda _t: "16.16")
    for p in set_dir.rglob("*"):
        if p.is_file():
            assert secret not in p.read_text(encoding="utf-8", errors="ignore")

    rargv = restore_mod.build_restore_argv(targets[0])
    assert secret not in " ".join(rargv)
    assert restore_mod.build_restore_env(targets[0])["PGPASSWORD"] == secret

    # 防御纵深：即使用户显式把 BACKUP_DIR 放进工作区，模型也不能读 dump。
    monkeypatch_ws = tmp_path / "workspace"
    monkeypatch_ws.mkdir()
    (monkeypatch_ws / "x.dump").write_bytes(b"secret")
    old = config.TOOL_WORKSPACE
    config.TOOL_WORKSPACE = monkeypatch_ws
    try:
        assert "拒绝访问" in tools_builtin.read_text_file("x.dump")
    finally:
        config.TOOL_WORKSPACE = old


def test_guard_restore_prefers_pap_restore_env(restore_mod, monkeypatch):
    monkeypatch.setenv(
        "PAP_RESTORE_STATE_DATABASE_URL",
        "postgresql://u@db:5432/restored_state")
    monkeypatch.setenv(
        "STATE_DATABASE_URL",
        "postgresql://u@db:5432/live_state")
    targets = restore_mod.resolve_restore_targets(["state"])
    assert targets[0].database == "restored_state"


# ---------------------------------------------------------------- guards

def test_guard_backup_rejects_multiple_pg_instances(backup_mod):
    env = {
        "STATE_BACKEND": "postgres",
        "USAGE_BACKEND": "postgres",
        "STATE_DATABASE_URL": "postgresql://u:p@db-a:5432/agent_poc",
        "USAGE_DATABASE_URL": "postgresql://u:p@db-b:5432/agent_poc",
    }
    with pytest.raises(backup_mod.BackupError):
        backup_mod.resolve_targets(env)


def test_guard_backup_rejects_older_pg_dump(backup_mod):
    with pytest.raises(backup_mod.BackupError):
        backup_mod.ensure_client_compatible("15.4", "16.16")
    backup_mod.ensure_client_compatible("16.16", "16.4")


def test_guard_restore_never_drops_non_tool_database(restore_mod):
    dropped = []

    class _Cursor:
        def execute(self, sql, params=None):
            dropped.append((sql, params))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Conn:
        autocommit = True

        def cursor(self):
            return _Cursor()

    restore_mod.drop_temp_database(_Conn(), "agent_poc")
    assert dropped == []
    restore_mod.drop_temp_database(_Conn(), "pap_verify_abc_state")
    assert len(dropped) == 1


def test_guard_backup_rejects_manifest_path_traversal(tmp_path, backup_mod):
    d = _write_set(tmp_path, "20261212T201500Z", verified=True,
                   created_at=datetime.now(timezone.utc))
    m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    m["databases"][0]["dump"] = "../evil.dump"
    (d / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(backup_mod.BackupError):
        backup_mod.load_manifest(d)


def test_guard_documented_cli_entrypoints_run_as_scripts():
    root = Path(__file__).resolve().parents[1]
    for script in ("tools/pg_backup.py", "tools/pg_restore.py"):
        result = subprocess.run(
            [sys.executable, str(root / script), "--help"],
            cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30)
        assert result.returncode == 0, (script, result.stderr)


def test_guard_backup_recovers_stale_lock_and_staging(tmp_path, backup_mod):
    (tmp_path / ".backup.lock").write_text(
        json.dumps({"pid": 999999, "created_at": "2000-01-01T00:00:00Z"}),
        encoding="utf-8")
    stale = tmp_path / ".staging-20200101T000000Z"
    stale.mkdir()
    (stale / "partial").write_text("x", encoding="utf-8")

    set_dir = backup_mod.backup(
        tmp_path, _targets(backup_mod),
        now=datetime(2026, 12, 12, 20, 15, tzinfo=timezone.utc),
        dump_runner=_dump_runner(), version_provider=lambda _t: "16.16")
    assert set_dir.is_dir()
    assert not stale.exists()


def test_guard_verify_failure_does_not_publish_backup(
        tmp_path, backup_mod, monkeypatch):
    from tools import pg_restore

    monkeypatch.setenv("PAP_RESTORE_MAINTENANCE_DATABASE_URL",
                       "postgresql://u:p@db:5432/postgres")
    monkeypatch.setattr(
        pg_restore, "verify_only",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("verify failed")))
    with pytest.raises(backup_mod.BackupError):
        backup_mod.backup(
            tmp_path, _targets(backup_mod),
            now=datetime(2026, 12, 12, 20, 15, tzinfo=timezone.utc),
            dump_runner=_dump_runner(), verify=True)
    assert not list(tmp_path.glob("pap-pg-*"))
    assert not (tmp_path / ".backup.lock").exists()


def test_guard_restore_requires_all_targets(tmp_path, backup_mod, restore_mod):
    d = _write_set(tmp_path, "20261212T201500Z", verified=True,
                   created_at=datetime.now(timezone.utc),
                   databases=["one", "two"])
    with pytest.raises(restore_mod.RestoreError):
        restore_mod.restore_set(d, [_target_for(backup_mod, "one")])


def test_guard_verify_restore_cleans_all_temp_databases_on_partial_failure(
        tmp_path, backup_mod, restore_mod):
    # AC7 已覆盖核心路径；这里锁定“任一失败也清理全部临时库”的契约。
    d = _write_set(tmp_path, "20261212T201500Z", verified=False,
                   created_at=datetime.now(timezone.utc),
                   databases=["one", "two"])
    calls: list[str] = []

    class _Cursor:
        def execute(self, sql, params=None):
            calls.append(sql)

        def fetchall(self):
            return []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Conn:
        autocommit = True

        def cursor(self):
            return _Cursor()

    def _restore(target, set_dir, dest_db):
        raise RuntimeError("first db fails")

    with pytest.raises(restore_mod.RestoreError):
        restore_mod.verify_only(
            d, [_target_for(backup_mod, "one"), _target_for(backup_mod, "two")],
            connect=lambda _url: _Conn(),
            maintenance_url=f"postgresql://u:{_TEST_SECRET}@db:5432/postgres",
            restore_runner=_restore,
        )
    assert sum("DROP DATABASE" in c for c in calls) == 2

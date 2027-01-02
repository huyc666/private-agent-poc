"""v0.71 / PLAN 10.3：部署组合启动告警。

AC1：SQLite 后端 + 其他活实例 → WARNING；
AC2：LDAP 启用但明文/跳过校验 + 生产模式（MOCK_LLM=false）→ WARNING；
AC3：单实例 SQLite、mock 模式、未启用/半配置 LDAP 不告警；
AC4：FencedCheckpointer 多节点 TOCTOU 已写入 spec 已知限制。
"""
import logging
import time
from pathlib import Path

from server import agent, config, db, instance
from server import main as server_main
from server.agent import runtime as agent_runtime


ROOT = Path(__file__).resolve().parent.parent
PEER_ID = "peer-host:1234:abcdef12"


def _insert_live_peer(peer_id: str = PEER_ID) -> None:
    instance.register()  # 建表（幂等登记本实例）
    conn = db.connect("state")
    try:
        ts = time.time()
        conn.execute(
            "INSERT OR REPLACE INTO cluster_instances"
            " (instance_id, hostname, pid, started_at, heartbeat_at,"
            " stopped_at, version) VALUES (?,?,?,?,?,NULL,?)",
            (peer_id, "peer-host", 1234, ts, ts, "0.71"))
        conn.commit()
    finally:
        conn.close()


def _warnings(caplog) -> list[str]:
    return [str(r.message) for r in caplog.records
            if r.levelno >= logging.WARNING and r.name == "server.main"]


def _enter_lifespan(client_factory) -> None:
    with client_factory():
        pass


def _enable_ldap(monkeypatch, url: str, validate: bool = True,
                 base_dn: str = "dc=example,dc=com") -> None:
    monkeypatch.setattr(config, "LDAP_ENABLED", True)
    monkeypatch.setattr(config, "LDAP_SERVER_URL", url)
    monkeypatch.setattr(config, "LDAP_BASE_DN", base_dn)
    monkeypatch.setattr(config, "LDAP_USER_FILTER", "")
    monkeypatch.setattr(config, "LDAP_TLS_VALIDATE", validate)


# ---------------------------------------------------------------- AC1 SQLite 多实例


def test_ac1_sqlite_with_live_peer_warns(
        client_factory, monkeypatch, caplog):
    """lifespan 集成：SQLite + 另一活实例 → 启动 WARNING。"""
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    _insert_live_peer()
    with caplog.at_level(logging.WARNING, logger="server.main"):
        _enter_lifespan(client_factory)
    assert any("STATE_BACKEND" in m and "多实例" in m
               for m in _warnings(caplog))


def test_ac1_sqlite_single_instance_no_warning(
        client_factory, monkeypatch, caplog):
    """lifespan 集成：单实例 SQLite（开发默认）不告警。"""
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    with caplog.at_level(logging.WARNING, logger="server.main"):
        _enter_lifespan(client_factory)
    assert not any("STATE_BACKEND" in m for m in _warnings(caplog))


def test_ac1_non_sqlite_backend_no_warning(monkeypatch, caplog):
    """非 SQLite 后端多实例是受支持部署，不告警。"""
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(instance, "live_ids", lambda now=None: {
        instance.INSTANCE_ID, PEER_ID})
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_sqlite_multi_instance(True)
    assert not _warnings(caplog)


def test_ac1_register_failed_no_warning(monkeypatch, caplog):
    """登记失败已 fail-closed，不叠加组合告警。"""
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    monkeypatch.setattr(instance, "live_ids", lambda now=None: {
        instance.INSTANCE_ID, PEER_ID})
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_sqlite_multi_instance(False)
    assert not _warnings(caplog)


# ---------------------------------------------------------------- AC2/AC3 LDAP 组合


def test_ac2_plain_ldap_in_production_warns(
        client_factory, monkeypatch, caplog):
    """lifespan 集成：真实模型模式 + 明文 LDAP → 启动 WARNING。

    build_agent 以 no-op 替换：本用例只验证告警，真实装配会把全局
    STATE.llm 留在真实模型上，污染后续用例。
    """
    async def _no_build():
        return None

    monkeypatch.setattr(agent_runtime, "build_agent", _no_build)
    monkeypatch.setattr(config, "MOCK_LLM", False)
    _enable_ldap(monkeypatch, "ldap://127.0.0.1:389")
    with caplog.at_level(logging.WARNING, logger="server.main"):
        _enter_lifespan(client_factory)
    assert any("LDAP" in m and "ldaps" in m for m in _warnings(caplog))


def test_ac2_tls_validate_off_in_production_warns(monkeypatch, caplog):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    _enable_ldap(monkeypatch, "ldaps://127.0.0.1:636", validate=False)
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_ldap_weak_transport()
    assert any("LDAP_TLS_VALIDATE" in m for m in _warnings(caplog))


def test_ac2_plain_ldap_and_no_verify_both_listed(monkeypatch, caplog):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    _enable_ldap(monkeypatch, "ldap://127.0.0.1:389", validate=False)
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_ldap_weak_transport()
    message = next(m for m in _warnings(caplog) if "LDAP" in m)
    assert "ldap://" in message and "LDAP_TLS_VALIDATE" in message


def test_ac2_ldaps_with_validation_no_warning(monkeypatch, caplog):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    _enable_ldap(monkeypatch, "ldaps://127.0.0.1:636", validate=True)
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_ldap_weak_transport()
    assert not _warnings(caplog)


def test_ac3_plain_ldap_in_mock_mode_no_warning(monkeypatch, caplog):
    monkeypatch.setattr(config, "MOCK_LLM", True)
    _enable_ldap(monkeypatch, "ldap://127.0.0.1:389", validate=False)
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_ldap_weak_transport()
    assert not _warnings(caplog)


def test_ac3_ldap_disabled_no_warning(monkeypatch, caplog):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    _enable_ldap(monkeypatch, "ldap://127.0.0.1:389")
    monkeypatch.setattr(config, "LDAP_ENABLED", False)
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_ldap_weak_transport()
    assert not _warnings(caplog)


def test_ac3_ldap_half_configured_no_warning(monkeypatch, caplog):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    _enable_ldap(monkeypatch, "ldap://127.0.0.1:389", base_dn="")
    with caplog.at_level(logging.WARNING, logger="server.main"):
        server_main._warn_ldap_weak_transport()
    assert not _warnings(caplog)


# ---------------------------------------------------------------- AC4 spec 记录


def test_ac4_toctou_recorded_in_multi_node_spec():
    text = (ROOT / "docs/specs/multi-node-scheduling-v0.63.md").read_text(
        encoding="utf-8")
    section = text.split("## 8. 已知边界与风险", 1)[1].split("## 9.", 1)[0]
    assert "FencedCheckpointer" in section
    assert "TOCTOU" in section


def test_ac4_security_spec_cross_references_multi_node():
    text = (ROOT / "docs/specs/security-hardening-v0.17.38.md").read_text(
        encoding="utf-8")
    section = text.split("### 3.7 竞态窗口的精确说明", 1)[1].split("## 四、", 1)[0]
    assert "多节点" in section
    assert "multi-node-scheduling-v0.63" in section

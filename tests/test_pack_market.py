"""包市场（7.3 spec）：索引端点 / 安装工具 / publish 脚本 / 解包防护 /
版本语义 / 审批流。红测试先行——实现（server/pack_market.py、
server/routes/pack_market.py、tools/pack_market_publish.py、
tools_admin.install_pack_from_market）落地前全部失败。"""
import asyncio
import hashlib
import io
import json
import logging
import stat
import zipfile

import pytest
import yaml

from server import config, packs, packsign, tools_admin


def _manifest(name: str, version: str = "1.0.0", **extra) -> dict:
    m = {"name": name, "version": version, "description": f"{name} 演示包",
         "core_version": ">=0.1.0"}
    m.update(extra)
    return m


def _mk_pack_dir(root, name: str, version: str = "1.0.0",
                 files: dict | None = None, sign: bool = False,
                 monkeypatch=None, key: str = "market-key"):
    """在 root 下落一个规范包目录；sign=True 时写入有效签名。"""
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "pack.yaml").write_text(
        yaml.safe_dump(_manifest(name, version), allow_unicode=True,
                       sort_keys=False), encoding="utf-8")
    for rel, text in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    if sign:
        monkeypatch.setattr(config, "PACK_SIGNING_KEY", key, raising=False)
        packsign.sign_pack_files(d)
    return d


def _zip_pack(pack_dir, name: str) -> bytes:
    """把包目录打成顶层单目录 <name>/ 的 zip 字节。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in sorted(pack_dir.rglob("*")):
            if p.is_file():
                zf.write(p, f"{name}/{p.relative_to(pack_dir).as_posix()}")
    return buf.getvalue()


def _publish(index_dir, zip_bytes: bytes, name: str, version: str):
    """手工把 zip + sha256 旁车落进索引目录（模拟 publish 成功产物）。"""
    index_dir.mkdir(parents=True, exist_ok=True)
    zf = index_dir / f"{name}-{version}.zip"
    zf.write_bytes(zip_bytes)
    (index_dir / f"{name}-{version}.zip.sha256").write_text(
        hashlib.sha256(zip_bytes).hexdigest(), encoding="utf-8")
    return zf


@pytest.fixture
def market_env(tmp_path, monkeypatch):
    """隔离 PACK_MARKET_INDEX_DIR / REMOTE_URL / PACKS_DIR 并复位缓存。"""
    index_dir = tmp_path / "packs_market"
    monkeypatch.setattr(config, "PACK_MARKET_INDEX_DIR", index_dir,
                        raising=False)
    monkeypatch.setattr(config, "PACK_MARKET_REMOTE_INDEX_URL", "",
                        raising=False)
    monkeypatch.setattr(config, "PACK_MARKET_ALLOW_INSECURE_HTTP", False,
                        raising=False)
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "", raising=False)
    monkeypatch.setattr(config, "PACKS_DIR", tmp_path / "packs")
    packs.invalidate_scan_cache()
    try:
        from server import pack_market
        pack_market.invalidate_index_cache()
    except ImportError:
        pass  # 红测试阶段：模块尚不存在
    yield index_dir


@pytest.fixture
def patch_interrupt(monkeypatch):
    """让审批门立即返回给定决议（与 test_tools_admin 同一模式）。"""
    import langgraph.types as lt

    def _patch(decision):
        monkeypatch.setattr(lt, "interrupt", lambda payload: decision)

    return _patch


# AC1 全链路

def test_ac1_publish_install_roundtrip(market_env, login_as, patch_interrupt,
                                       monkeypatch):
    """强制模式：publish 已签名包 → 索引可见 → 安装全链路生效。"""
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "market-key")
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src",
                            "hr-ops", "1.0.0",
                            files={"prompt.md": "# HR 领域"},
                            sign=True, monkeypatch=monkeypatch)
    _publish(market_env, _zip_pack(pack_dir, "hr-ops"), "hr-ops", "1.0.0")

    from server import pack_market
    idx = pack_market.scan_index()
    assert [e["name"] for e in idx] == ["hr-ops"]
    assert idx[0]["version"] == "1.0.0" and idx[0]["description"]

    login_as("boss", "approver")
    patch_interrupt({"approve": True})
    out = asyncio.run(tools_admin.install_pack_from_market("hr-ops"))
    assert "安装" in out and "成功" in out

    packs.invalidate_scan_cache()
    assert "hr-ops" in [p["name"] for p in packs.list_packs()]
    assert (config.PACKS_DIR / "hr-ops" / "pack.yaml").is_file()


# AC2 篡改拒绝

def test_ac2_tampered_zip_rejected(market_env, login_as, patch_interrupt,
                                   monkeypatch):
    """zip 内容被改一个字节 → sha256 不符 → 拒绝。"""
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "market-key")
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "ev-ops",
                            sign=True, monkeypatch=monkeypatch)
    zf = _publish(market_env, _zip_pack(pack_dir, "ev-ops"), "ev-ops", "1.0.0")
    data = bytearray(zf.read_bytes())
    data[-100] ^= 0xFF  # 篡改 zip 内容一个字节
    zf.write_bytes(bytes(data))

    login_as("boss", "approver")
    patch_interrupt({"approve": True})
    out = asyncio.run(tools_admin.install_pack_from_market("ev-ops"))
    assert "sha256" in out.lower() and "不符" in out
    assert not (config.PACKS_DIR / "ev-ops").exists()


# AC3 验签拒绝

def test_ac3_invalid_signature_rejected(market_env, login_as, patch_interrupt,
                                        monkeypatch):
    """改 pack.yaml 后不重签 → 装前验签拒绝。"""
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "market-key")
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "sig-ops",
                            sign=True, monkeypatch=monkeypatch)
    with open(pack_dir / "pack.yaml", "a", encoding="utf-8") as f:
        f.write("tampered: true\n")  # 改内容不重签
    _publish(market_env, _zip_pack(pack_dir, "sig-ops"), "sig-ops", "1.0.0")

    login_as("boss", "approver")
    patch_interrupt({"approve": True})
    out = asyncio.run(tools_admin.install_pack_from_market("sig-ops"))
    assert "签名" in out and ("无效" in out or "拒绝" in out)
    assert not (config.PACKS_DIR / "sig-ops").exists()


# AC4 版本语义

def test_ac4_upgrade_and_rollback_semantics(market_env, login_as,
                                            patch_interrupt, monkeypatch):
    """低版本已装 + 索引高版本 → 升级；同版本 → 拒绝；非标准版本号 → 拒绝。"""
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "market-key")
    _mk_pack_dir(config.PACKS_DIR, "ver-ops", "1.0.0")
    packs.invalidate_scan_cache()
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "ver-ops",
                            "2.0.0", sign=True, monkeypatch=monkeypatch)
    _publish(market_env, _zip_pack(pack_dir, "ver-ops"), "ver-ops", "2.0.0")

    login_as("boss", "approver")
    patch_interrupt({"approve": True})
    out = asyncio.run(tools_admin.install_pack_from_market("ver-ops"))
    assert "升级" in out
    assert "2.0.0" in (config.PACKS_DIR / "ver-ops" / "pack.yaml").read_text(
        encoding="utf-8")

    out = asyncio.run(tools_admin.install_pack_from_market("ver-ops"))
    assert "拒绝" in out or "已装版本" in out

    bad_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src2", "bad-ops",
                           "0.1.0-beta", sign=True, monkeypatch=monkeypatch)
    _publish(market_env, _zip_pack(bad_dir, "bad-ops"), "bad-ops",
             "0.1.0-beta")
    from server import pack_market
    assert "bad-ops" not in [e["name"] for e in pack_market.scan_index()]
    out = asyncio.run(tools_admin.install_pack_from_market("bad-ops"))
    assert ("未找到" in out or "不存在" in out or "拒绝" in out
            or "不合规" in out), out


# AC5 解包防护

def _evil_zip(kind: str, name: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{name}/pack.yaml",
                    f"name: {name}\nversion: 1.0.0\n")
        if kind == "zipslip":
            zf.writestr("../escape.txt", "pwned")
        elif kind == "symlink":
            zi = zipfile.ZipInfo(f"{name}/link.py")
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, "/etc/passwd")
    return buf.getvalue()


@pytest.mark.parametrize("kind", ["zipslip", "symlink"])
def test_ac5_zipslip_and_symlink_rejected(market_env, login_as,
                                          patch_interrupt, monkeypatch, kind):
    """zip-slip 与符号链接条目 → 解包阶段拒绝。"""
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "market-key")
    market_env.mkdir(parents=True, exist_ok=True)
    name = f"evil-{kind}"
    data = _evil_zip(kind, name)
    zf_path = market_env / f"{name}-1.0.0.zip"
    zf_path.write_bytes(data)
    (market_env / f"{name}-1.0.0.zip.sha256").write_text(
        hashlib.sha256(data).hexdigest(), encoding="utf-8")
    login_as("boss", "approver")
    patch_interrupt({"approve": True})
    out = asyncio.run(tools_admin.install_pack_from_market(name))
    assert ("路径" in out or "穿越" in out or "符号链接" in out
            or "拒绝" in out), f"{kind}: {out}"
    assert not (config.PACKS_DIR / name).exists()
    assert not (config.PACKS_DIR.parent / "escape.txt").exists()


def test_ac5_streaming_size_limit(market_env, login_as, patch_interrupt,
                                  monkeypatch):
    """声明大小正常但实际解压超限的构造包 → 流式累计中止。"""
    from server import pack_market
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "")
    monkeypatch.setattr(pack_market, "_MAX_UNPACK_BYTES", 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb-ops/pack.yaml",
                    "name: bomb-ops\nversion: 1.0.0\n")
        zf.writestr("bomb-ops/big.txt", "x" * (1024 * 1024))
    data = buf.getvalue()
    market_env.mkdir(parents=True, exist_ok=True)
    (market_env / "bomb-ops-1.0.0.zip").write_bytes(data)
    (market_env / "bomb-ops-1.0.0.zip.sha256").write_text(
        hashlib.sha256(data).hexdigest(), encoding="utf-8")
    login_as("boss", "approver")
    patch_interrupt({"approve": True})
    out = asyncio.run(tools_admin.install_pack_from_market("bomb-ops"))
    assert ("上限" in out or "超限" in out or "中止" in out
            or "大小" in out), out
    assert not (config.PACKS_DIR / "bomb-ops").exists()


# AC6 远端 fail-closed

def test_ac6_unreachable_remote_fail_closed(market_env, login_as,
                                            patch_interrupt, monkeypatch):
    """远端不可达 → 明确报错，不静默回退内置索引。"""
    monkeypatch.setattr(config, "PACK_MARKET_REMOTE_INDEX_URL",
                        "https://127.0.0.1:1/index.json")
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "local-ops")
    _publish(market_env, _zip_pack(pack_dir, "local-ops"), "local-ops",
             "1.0.0")
    login_as("boss", "approver")
    patch_interrupt({"approve": True})
    out = asyncio.run(tools_admin.install_pack_from_market("local-ops"))
    assert ("远端" in out or "不可达" in out or "失败" in out), out


# AC7 审批流

def test_ac7_user_role_goes_through_approval(market_env, login_as,
                                             monkeypatch):
    """user 角色发起安装 → 进入审批流（interrupt）。"""
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "usr-ops")
    _publish(market_env, _zip_pack(pack_dir, "usr-ops"), "usr-ops", "1.0.0")

    login_as("alice", "user")
    seen = {}
    import langgraph.types as lt

    def _interrupt(payload):
        seen.update(payload)
        return {"approve": True}

    monkeypatch.setattr(lt, "interrupt", _interrupt)
    asyncio.run(tools_admin.install_pack_from_market("usr-ops"))
    assert seen.get("kind") == "approval"
    assert seen.get("tool") == "install_pack_from_market"
    assert "usr-ops" in json.dumps(seen.get("args", {}), ensure_ascii=False)
    packs.invalidate_scan_cache()
    assert "usr-ops" in [p["name"] for p in packs.list_packs()]


def test_ac7_reject_blocks_install(market_env, login_as, patch_interrupt):
    """审批拒绝 → 不落盘。"""
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "rej-ops")
    _publish(market_env, _zip_pack(pack_dir, "rej-ops"), "rej-ops", "1.0.0")
    login_as("alice", "user")
    patch_interrupt({"approve": False})
    out = asyncio.run(tools_admin.install_pack_from_market("rej-ops"))
    assert "拒绝" in out or "未执行" in out
    assert not (config.PACKS_DIR / "rej-ops").exists()


# AC8 publish 验签门禁

def _run_publish(name: str, key: str, packs_dir, index_dir):
    import os
    import subprocess
    import sys
    return subprocess.run(
        [sys.executable, "tools/pack_market_publish.py", name],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ,
             "PYTHONIOENCODING": "utf-8",
             "PACK_SIGNING_KEY": key,
             "PACKS_DIR": str(packs_dir),
             "PACK_MARKET_INDEX_DIR": str(index_dir)})


def test_ac8_publish_rejects_unsigned_in_enforced_mode(market_env,
                                                       monkeypatch):
    """强制模式下未签名包 → publish 脚本拒绝入索引。"""
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "market-key")
    _mk_pack_dir(config.PACKS_DIR, "unpub-ops")
    packs.invalidate_scan_cache()
    r = _run_publish("unpub-ops", "market-key", config.PACKS_DIR, market_env)
    assert r.returncode != 0
    assert not list(market_env.glob("unpub-ops-*.zip"))


def test_ac8_publish_signed_ok(market_env, monkeypatch):
    """已签名包 → publish 成功，索引产物齐全。"""
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "market-key")
    _mk_pack_dir(config.PACKS_DIR, "pub-ops", "1.2.0",
                 sign=True, monkeypatch=monkeypatch)
    packs.invalidate_scan_cache()
    r = _run_publish("pub-ops", "market-key", config.PACKS_DIR, market_env)
    assert r.returncode == 0, r.stderr
    assert (market_env / "pub-ops-1.2.0.zip").is_file()
    assert (market_env / "pub-ops-1.2.0.zip.sha256").is_file()


# 端点

def test_index_endpoint_401_and_200(market_env, client_factory, make_user):
    """GET /api/pack-market/index：未认证 401；认证后 200 且结构正确。"""
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "ep-ops")
    _publish(market_env, _zip_pack(pack_dir, "ep-ops"), "ep-ops", "1.0.0")

    client = client_factory()
    assert client.get("/api/pack-market/index").status_code == 401

    key = make_user("viewer", "user")
    r = client.get("/api/pack-market/index",
                   headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200
    body = r.json()
    assert "packages" in body
    assert "ep-ops" in [p["name"] for p in body["packages"]]


def test_files_endpoint_path_traversal_rejected(market_env, client_factory,
                                                make_user):
    """GET /api/pack-market/files/{filename}：基名白名单，路径穿越拒绝。"""
    key = make_user("viewer2", "user")
    client = client_factory()
    for bad in ("../etc/passwd", "..%2Fsecret", "a b.zip", "noext"):
        r = client.get(f"/api/pack-market/files/{bad}",
                       headers={"Authorization": f"Bearer {key}"})
        assert r.status_code in (400, 404), f"{bad}: {r.status_code}"
    r = client.get("/api/pack-market/files/ghost-ops-1.0.0.zip",
                   headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 404


# 索引缓存失效

def test_index_cache_invalidation_on_publish(market_env):
    """publish 新 zip 后索引缓存失效重建（条目集签名变化触发）。"""
    from server import pack_market
    pack_dir = _mk_pack_dir(config.PACKS_DIR.parent / "src", "c1")
    _publish(market_env, _zip_pack(pack_dir, "c1"), "c1", "1.0.0")
    first = pack_market.scan_index()
    assert [e["name"] for e in first] == ["c1"]

    pack_dir2 = _mk_pack_dir(config.PACKS_DIR.parent / "src", "c2")
    _publish(market_env, _zip_pack(pack_dir2, "c2"), "c2", "1.0.0")
    second = pack_market.scan_index()
    assert {e["name"] for e in second} == {"c1", "c2"}


# v0.70：远端索引 https-only

class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self._body
        out, self._body = self._body[:size], self._body[size:]
        return out


def _remote_index_body(zip_field: str) -> bytes:
    return json.dumps({"packages": [{
        "name": "remote-ops",
        "version": "1.0.0",
        "description": "远端包",
        "zip": zip_field,
        "sha256": "0" * 64,
        "size": 1,
    }]}).encode("utf-8")


def test_v070_http_remote_rejected_by_default(market_env, monkeypatch):
    """默认拒绝 HTTP，且 scheme 检查发生在任何网络访问之前。"""
    from server import pack_market

    monkeypatch.setattr(config, "PACK_MARKET_REMOTE_INDEX_URL",
                        "http://example.invalid/index.json")

    def _must_not_fetch(*args, **kwargs):
        raise AssertionError("HTTP 索引不应发起网络请求")

    monkeypatch.setattr(pack_market, "urlopen", _must_not_fetch)
    with pytest.raises(ValueError) as exc:
        pack_market.get_packages()
    message = str(exc.value)
    assert "仅支持 https" in message
    assert "PACK_MARKET_ALLOW_INSECURE_HTTP" in message


def test_v070_https_remote_allowed_by_default(market_env, monkeypatch):
    """默认配置下 HTTPS 索引与同源 HTTPS zip 正常解析。"""
    from server import pack_market

    body = _remote_index_body("remote-ops-1.0.0.zip")
    seen = []

    def _fake_urlopen(url, timeout):
        seen.append(url)
        return _FakeResponse(body)

    monkeypatch.setattr(pack_market, "urlopen", _fake_urlopen)
    packages = pack_market._fetch_remote_index(
        "https://packs.example.invalid/index.json")
    assert packages[0]["zip_url"] == (
        "https://packs.example.invalid/remote-ops-1.0.0.zip")
    assert seen == ["https://packs.example.invalid/index.json"]


def test_v070_http_opt_in_allows_same_origin_only(market_env, monkeypatch):
    """显式 opt-in 后允许 HTTP，但不同源 zip 仍被跳过。"""
    from server import pack_market

    monkeypatch.setattr(config, "PACK_MARKET_ALLOW_INSECURE_HTTP", True)
    seen = []

    def _fake_urlopen(url, timeout):
        seen.append(url)
        return _FakeResponse(json.dumps({"packages": [
            {"name": "ok", "version": "1.0.0", "zip": "ok.1.0.0.zip",
             "sha256": "0" * 64},
            {"name": "cross", "version": "1.0.0",
             "zip": "http://evil.example.invalid/cross.zip",
             "sha256": "0" * 64},
        ]}).encode("utf-8"))

    monkeypatch.setattr(pack_market, "urlopen", _fake_urlopen)
    packages = pack_market._fetch_remote_index(
        "http://packs.internal.invalid/index.json")
    assert [p["name"] for p in packages] == ["ok"]
    assert packages[0]["zip_url"] == (
        "http://packs.internal.invalid/ok.1.0.0.zip")
    assert seen == ["http://packs.internal.invalid/index.json"]


def test_v070_startup_warns_when_http_opt_in(client_factory, monkeypatch,
                                             caplog):
    """显式 opt-in + HTTP 索引 → 启动 WARNING。"""
    monkeypatch.setattr(config, "PACK_MARKET_REMOTE_INDEX_URL",
                        "http://packs.internal.invalid/index.json")
    monkeypatch.setattr(config, "PACK_MARKET_ALLOW_INSECURE_HTTP", True)
    with caplog.at_level(logging.WARNING, logger="server.main"):
        with client_factory():
            pass
    assert any("PACK_MARKET_ALLOW_INSECURE_HTTP" in r.message
               and "http" in r.message.lower() for r in caplog.records)


@pytest.mark.parametrize("remote,allow", [
    ("https://packs.example.invalid/index.json", True),
    ("http://packs.internal.invalid/index.json", False),
])
def test_v070_no_opt_in_warning_without_insecure_http(
        client_factory, monkeypatch, caplog, remote, allow):
    """HTTPS，或未 opt-in 的 HTTP，不输出 opt-in 启动告警。"""
    monkeypatch.setattr(config, "PACK_MARKET_REMOTE_INDEX_URL", remote)
    monkeypatch.setattr(config, "PACK_MARKET_ALLOW_INSECURE_HTTP", allow)
    with caplog.at_level(logging.WARNING, logger="server.main"):
        with client_factory():
            pass
    assert not any("PACK_MARKET_ALLOW_INSECURE_HTTP" in r.message
                   for r in caplog.records)

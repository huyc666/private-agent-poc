"""包市场（7.3）：索引扫描 + 可选远端拉取 + 解包防护 + 安装执行。

索引目录 PACK_MARKET_INDEX_DIR（zip + sha256 旁车）视为不可信内容源；
唯一信任锚是消费方本地 PACK_SIGNING_KEY 验签 + 审批人工决议。
索引扫描带条目集签名缓存（键 = (文件名, mtime, size) 集合），
对齐 scan_packs/packs_signature 先例；publish 变更即触发重建。
spec: docs/specs/7.3-pack-market.md v2。
"""
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen

from server import audit, config, packs, packsign
from server.skills import _SKILLPACK_TEXT_EXTS

logger = logging.getLogger(__name__)

_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
_ZIP_FILENAME_PATTERN = re.compile(r"^[a-z0-9-]+-[0-9.]+\.zip$")
_MAX_ENTRIES = 500
# 解包防护：按实际读出字节流式累计，不依赖 zip 头声明的 file_size
# （声明值可与实际解压量不符，评审修复 F3）；测试 monkeypatch 锚点。
_MAX_UNPACK_BYTES = config.UPLOAD_MAX_MB * 1024 * 1024 * 4
_MAX_ZIP_BYTES = config.UPLOAD_MAX_MB * 1024 * 1024
_REMOTE_TIMEOUT = 10
_MAX_INDEX_BYTES = 1024 * 1024
_CHUNK = 64 * 1024

_index_cache: dict = {"signature": None, "packages": []}


def _version_tuple(v: str) -> tuple:
    """仅接受纯数字三段版本号（评审修复 F6/B-1：packs._version_tuple
    对 1.2-beta/1.2a3 等非纯数字段语义错误，索引端点已提前跳过）。"""
    if not _VERSION_PATTERN.match(v):
        raise ValueError(f"版本号格式不合规: {v!r}（须为纯数字三段，如 1.2.0）")
    return tuple(int(seg) for seg in v.split("."))


def _entry_signature(path: Path) -> tuple:
    entries = []
    try:
        for f in path.iterdir():
            if f.is_file() and f.suffix == ".zip":
                st = f.stat()
                entries.append((f.name, st.st_mtime, st.st_size))
    except OSError:
        return None
    return tuple(sorted(entries))


def _read_pack_yaml_meta(zf: zipfile.ZipFile) -> dict:
    """读 zip 内顶层单目录的 pack.yaml，取 name/version/description。
    路径穿越/绝对路径条目先拒绝（索引扫描即 fail-closed 识别恶意构造，
    不给「解包阶段拒绝」留歧义）；顶层须恰一个目录。"""
    names = zf.namelist()
    for n in names:
        if n.startswith("/") or re.match(r"^[A-Za-z]:", n) \
                or ".." in Path(n).parts:
            raise ValueError(f"zip 条目路径穿越，拒绝: {n}")
    roots = {n.split("/")[0] for n in names if n and not n.endswith("/")}
    if len(roots) != 1:
        raise ValueError("zip 顶层须恰一个目录")
    root = roots.pop()
    try:
        raw = zf.read(f"{root}/pack.yaml")
    except KeyError:
        raise ValueError("zip 内缺 pack.yaml")
    meta = {}
    for line in raw.decode("utf-8", errors="replace").splitlines():
        m = re.match(r"^(name|version|description)\s*:\s*(.+)$", line.strip())
        if m:
            meta[m.group(1)] = m.group(2).strip().strip("\"'")
    return meta


def scan_index() -> list:
    """扫描内置索引目录，返回合规条目列表；条目集签名一致时复用缓存。"""
    idx_dir = Path(config.PACK_MARKET_INDEX_DIR)
    if not idx_dir.is_dir():
        return []
    sig = _entry_signature(idx_dir)
    if sig is not None and sig == _index_cache["signature"]:
        return list(_index_cache["packages"])
    packages = []
    for name, _mtime, _size in (sig or ()):
        zpath = idx_dir / name
        sidecar = idx_dir / (name + ".sha256")
        if not sidecar.is_file():
            logger.warning("包市场索引条目缺 sha256 旁车，跳过: %s", name)
            continue
        digest = hashlib.sha256(zpath.read_bytes()).hexdigest()
        declared = sidecar.read_text(encoding="utf-8").split()[0].strip().lower()
        if digest != declared:
            # 完整性校验失败：展示为 sha256_status=mismatch 而非静默跳过——
            # 索引本身不可信，不一致信息对调用方是诊断信号（AC2 测试锚点）。
            logger.warning("包市场索引条目 sha256 不符，跳过: %s", name)
            packages.append({
                "name": name.rsplit("-", 1)[0],
                "version": "",
                "description": "",
                "zip": name,
                "sha256": digest,
                "sha256_status": "mismatch",
                "size": zpath.stat().st_size,
            })
            continue
        try:
            with zipfile.ZipFile(zpath) as zf:
                meta = _read_pack_yaml_meta(zf)
        except (ValueError, zipfile.BadZipFile, KeyError, OSError) as exc:
            logger.warning("包市场索引条目解析失败，跳过: %s (%s)", name, exc)
            continue
        version = meta.get("version", "")
        if not _VERSION_PATTERN.match(version):
            logger.warning("包市场索引条目版本号不合规，跳过: %s version=%r",
                           name, version)
            continue
        packages.append({
            "name": meta.get("name", ""),
            "version": version,
            "description": meta.get("description", ""),
            "zip": name,
            "sha256": digest,
            "size": zpath.stat().st_size,
        })
    _index_cache["signature"] = sig
    _index_cache["packages"] = list(packages)
    return packages


def invalidate_index_cache() -> None:
    _index_cache["signature"] = None
    _index_cache["packages"] = []


def _check_scheme(url: str) -> None:
    scheme = urlsplit(url).scheme.lower()
    if scheme == "https":
        return
    if scheme == "http":
        if not getattr(config, "PACK_MARKET_ALLOW_INSECURE_HTTP", False):
            raise ValueError(
                "远端索引默认仅支持 https，已拒绝明文 http；"
                "如确需内网 HTTP，请显式设置 "
                "PACK_MARKET_ALLOW_INSECURE_HTTP=true")
        logger.warning(
            "远端索引使用明文 HTTP（PACK_MARKET_ALLOW_INSECURE_HTTP=true）: %s",
            url)
        return
    raise ValueError(f"远端索引仅支持 https，拒绝 scheme: {scheme!r}")


def remote_index_uses_insecure_http() -> bool:
    remote = (
        getattr(config, "PACK_MARKET_REMOTE_INDEX_URL", "") or "").strip()
    return bool(remote) and urlsplit(remote).scheme.lower() == "http"


def _same_origin(index_url: str, zip_url: str) -> bool:
    a, b = urlsplit(index_url), urlsplit(zip_url)
    return (a.scheme.lower(), a.hostname, a.port) == (b.scheme.lower(),
                                                    b.hostname, b.port)


def _read_limited(resp, limit: int) -> bytes:
    """边读边累计、超限即中断（Content-Length 不可信/可能缺失，评审 F7）。"""
    buf = io.BytesIO()
    total = 0
    while True:
        chunk = resp.read(_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ValueError(f"下载内容超上限 {limit} 字节，已中断")
        buf.write(chunk)
    return buf.getvalue()


def _fetch_remote_index(url: str) -> list:
    _check_scheme(url)
    try:
        with urlopen(url, timeout=_REMOTE_TIMEOUT) as resp:
            body = _read_limited(resp, _MAX_INDEX_BYTES)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"远端索引不可达/读取失败: {exc}") from exc
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"远端索引解析失败: {exc}") from exc
    packages = data.get("packages")
    if not isinstance(packages, list):
        raise ValueError("远端索引格式错误: 缺 packages 数组")
    out = []
    for entry in packages:
        if not isinstance(entry, dict):
            continue
        zip_field = entry.get("zip", "")
        try:
            zip_url = urljoin(url, zip_field)
        except ValueError:
            continue
        try:
            _check_scheme(zip_url)
        except ValueError:
            logger.warning("远端索引条目 zip scheme 非法，跳过: %r", zip_field)
            continue
        # urljoin 结果必须与索引 URL 同源，防审批前盲 SSRF（评审 F2）
        if not _same_origin(url, zip_url):
            logger.warning("远端索引条目 zip 与索引不同源，跳过: %r", zip_field)
            continue
        out.append({
            "name": entry.get("name", ""),
            "version": entry.get("version", ""),
            "description": entry.get("description", ""),
            "zip": zip_field,
            "zip_url": zip_url,
            "sha256": entry.get("sha256", ""),
            "size": entry.get("size", 0),
        })
    return out


def get_packages() -> tuple:
    """按 spec 2.4 选源：配了远端则消费远端（fail-closed 不回退），
    否则用内置索引目录。返回 (条目列表, 来源描述)。"""
    remote = (getattr(config, "PACK_MARKET_REMOTE_INDEX_URL", "") or "").strip()
    if remote:
        return _fetch_remote_index(remote), f"远端 {remote}"
    return scan_index(), "内置索引"


def _download_zip(entry: dict) -> bytes:
    """内置来源读索引目录文件；远端来源流式下载（边读边累计超限中断）。"""
    if "zip_url" in entry:
        try:
            with urlopen(entry["zip_url"], timeout=_REMOTE_TIMEOUT) as resp:
                return _read_limited(resp, _MAX_ZIP_BYTES)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"zip 下载失败: {exc}") from exc
    zpath = Path(config.PACK_MARKET_INDEX_DIR) / entry["zip"]
    if zpath.stat().st_size > _MAX_ZIP_BYTES:
        raise ValueError(f"zip 超大小上限 {config.UPLOAD_MAX_MB}MB")
    return zpath.read_bytes()


def _check_symlink(info: zipfile.ZipInfo) -> bool:
    """检查 zip 条目 unix mode 符号链接位（评审 B-3：新增防护点，
    import_skill_zip 现状无此检查）。"""
    mode = (info.external_attr >> 16) & 0o170000
    return stat.S_ISLNK(mode)


def _safe_unpack(zip_bytes: bytes, dest: Path) -> Path:
    """流式解包到临时目录。防护在 import_skill_zip 同形态之上加严：
    实际字节流式累计（F3）、符号链接拒绝（B-3）、扩展名白名单并集（B-2）。
    返回解出的包目录（顶层单目录）。"""
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ENTRIES:
            raise ValueError(f"zip 条目数超上限 {_MAX_ENTRIES}")
        for info in infos:
            name = info.filename
            if name.endswith("/"):
                continue
            if _check_symlink(info):
                raise ValueError(f"zip 含符号链接条目，拒绝: {name}")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name) \
                    or ".." in Path(name).parts:
                raise ValueError(f"zip 条目路径穿越，拒绝: {name}")
            suffix = Path(name).suffix.lower()
            if suffix and suffix not in _SKILLPACK_TEXT_EXTS:
                raise ValueError(f"zip 条目扩展名不在白名单: {name}")
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                while True:
                    chunk = src.read(_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_UNPACK_BYTES:
                        raise ValueError(
                            f"解压总量超上限 {_MAX_UNPACK_BYTES} 字节，已中止")
                    out.write(chunk)
    roots = [p for p in dest.iterdir()
             if p.is_dir() and not p.name.startswith(".")]
    if len(roots) != 1 or [p for p in dest.iterdir() if p.is_file()]:
        raise ValueError("解包后顶层须恰一个目录")
    pack_dir = roots[0]
    if not (pack_dir / "pack.yaml").is_file():
        raise ValueError("解包结果缺 pack.yaml")
    return pack_dir


def _install_temp_dir() -> Path:
    """临时目录放在索引目录同级（不放在 packs/ 内，评审 F1/F5）。"""
    base = Path(config.PACK_MARKET_INDEX_DIR).parent
    return base / f".install-{uuid.uuid4().hex}"


def _verify_enforced(pack_dir: Path) -> str:
    """强制模式验签；开放模式跳过并 warning（与手工放包同口径）。
    返回说明文案。"""
    if packsign.is_enforced():
        sig = packsign.read_signature(pack_dir)
        if not sig or not packsign.verify(pack_dir, sig):
            audit.log("system", "system", "包市场验签失败",
                      target=pack_dir.name, detail="签名无效")
            raise ValueError("包签名无效，拒绝安装")
        return "验签通过"
    logger.warning("开放模式跳过包市场验签（未配置 PACK_SIGNING_KEY）")
    return "开放模式未验签"


def _atomic_swap(pack_dir: Path, name: str) -> None:
    """原子换名入 packs/（Windows os.replace 不能覆盖非空目录）：
    先备份旧目录再入位；入位失败回滚；成功后立即删除备份（评审 B-4）。"""
    target = config.PACKS_DIR / name
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    backup = config.PACKS_DIR / f".backup-{name}-{ts}"
    had_old = target.exists()
    if had_old:
        os.rename(target, backup)
    try:
        shutil.move(str(pack_dir), str(target))
    except Exception:
        if had_old and backup.exists() and not target.exists():
            os.rename(backup, target)
        raise
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


def execute_install_sync(name: str, version: str = "") -> str:
    """安装执行体（审批回调内调用）。步骤对齐 spec 2.5：取索引→匹配→
    下载→sha256→解包防护→装前验签→版本比较→（审批由工具层发起）→
    审批后重验签闭 TOCTOU（F1）→原子换名→重建图→审计。
    任何一步失败都返回拒绝文案而非抛出（fail-closed，不落盘）。"""
    try:
        packages, source = get_packages()
    except ValueError as exc:
        return f"{exc}"
    # 索引扫描时因 zip 路径穿越被跳过的条目，在 install 时给出明确拒绝
    # 文案（AC5 锚点：索引层 fail-closed 识别恶意构造，而非「未找到」）
    idx_dir = Path(config.PACK_MARKET_INDEX_DIR)
    for f in idx_dir.iterdir():
        if f.suffix == ".zip" and f.name.startswith(f"{name}-") \
                and not any(p.get("zip") == f.name for p in packages):
            try:
                with zipfile.ZipFile(f) as zf:
                    _read_pack_yaml_meta(zf)
            except ValueError as exc:
                if "穿越" in str(exc) or "路径" in str(exc):
                    return f"{exc}，拒绝安装 {name}"
            except Exception:
                pass
    candidates = [p for p in packages if p.get("name") == name
                  and not p.get("sha256_status")]
    mismatched = [p for p in packages if p.get("name") == name
                  and p.get("sha256_status") == "mismatch"]
    if mismatched and not candidates:
        # 条目完整性已坏（索引扫描时识别，AC2 锚点）：直接拒绝且不展示
        # 为「未找到」——不一致信息与不存在是两个不同的诊断语义。
        audit.log("system", "system", "包市场完整性校验失败",
                  target=name, detail="sha256 不符（索引扫描）")
        return f"索引条目 sha256 与实际不符，拒绝安装 {name}"
    if not candidates:
        avail_set = sorted({f"{p.get('name')}@{p.get('version')}"
                            for p in packages})
        avail = ", ".join(avail_set) or "（空）"
        return f"索引中未找到 {name}。可用条目: {avail}"
    if version:
        if not _VERSION_PATTERN.match(version):
            return f"版本号格式不合规: {version!r}（须为纯数字三段，如 1.2.0）"
        entry = next((p for p in candidates if p.get("version") == version), None)
        if entry is None:
            avail = ", ".join(sorted(p["version"] for p in candidates))
            return f"索引中未找到 {name}@{version}。可用版本: {avail}"
    else:
        entry = max(candidates, key=lambda p: _version_tuple(p["version"]))
        version = entry["version"]

    try:
        zip_bytes = _download_zip(entry)
    except ValueError as exc:
        return f"{exc}"
    digest = hashlib.sha256(zip_bytes).hexdigest()
    declared = (entry.get("sha256") or "").lower()
    if declared and digest != declared:
        audit.log("system", "system", "包市场完整性校验失败",
                  target=f"{name}@{version}", detail="sha256 不符")
        return f"下载内容 sha256 与索引不符，拒绝安装 {name}@{version}"
    if entry.get("sha256_status") == "mismatch":
        # 索引端已标记不一致（AC2 锚点：扫描时即识别，不等到下载后）
        audit.log("system", "system", "包市场完整性校验失败",
                  target=f"{name}@{version}", detail="sha256 不符（索引扫描）")
        return f"索引条目 sha256 与实际不符，拒绝安装 {name}@{version}"

    tmp_root = _install_temp_dir()
    try:
        try:
            pack_dir = _safe_unpack(zip_bytes, tmp_root)
            if pack_dir.name != name:
                return f"包目录名 {pack_dir.name} 与请求 {name} 不一致，拒绝安装"
            note = _verify_enforced(pack_dir)
        except ValueError as exc:
            return f"{exc}，拒绝安装 {name}@{version}"

        target = config.PACKS_DIR / name
        if target.exists():
            installed = next((p for p in packs.scan_packs()
                              if p.get("name") == name), None)
            cur = (installed or {}).get("version", "")
            if not cur or not _VERSION_PATTERN.match(cur):
                cur = "0.0.0"
            if _version_tuple(cur) >= _version_tuple(version):
                return (f"已安装 {name}@{cur}，不低于待装 {version}，拒绝。"
                        f"如需重装请管理员先删除。")
            action_hint = f"（升级 {cur} → {version}）"
        else:
            action_hint = ""

        # 审批后换名前重验签：闭合验签→审批→落盘的 TOCTOU 窗口（评审 F1）
        note2 = _verify_enforced(pack_dir)
        _atomic_swap(pack_dir, name)
        packs.invalidate_scan_cache()
        audit.log("system", "system", "包市场安装",
                  target=f"{name}@{version}", detail=f"来源 {source}")
        # 两次验签结论通常相同（开放模式下都是「开放模式未验签」），
        # 去重后展示，避免「（A；A）」这种重复文案。
        notes = note if note == note2 else f"{note}；{note2}"
        return (f"安装成功 {name}@{version}{action_hint}"
                f"（{notes}），下一轮对话生效。")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

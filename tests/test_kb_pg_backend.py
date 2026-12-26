"""P18.4（spec docs/specs/18.4-kb-pg-backend.md）离线层验收测试。

覆盖 §5.1：配置契约（AC5）、模块边界与 DDL 形态（AC2）、fail-fast 与
错误矩阵（AC6）、基准旁路不串生产路径（AC9）、包工具与沙箱白名单（AC7）、
容量脚本产物（AC8）。全部用例不需要 PostgreSQL 实例。

PG 实连用例见 tests/test_kb_pg_parity.py（RUN_PG_TESTS=1 门控）。
"""
import ast
import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
MODULE_PATH = SERVER / "kb_index_pg.py"
PACK_TOOLS = (
    ROOT / "packs" / "core-knowledge" / "tools" / "search_common_knowledge.py",
    ROOT / "packs" / "kb-demo" / "tools" / "search_hr_knowledge.py",
    ROOT / "packs" / "kb-finance-demo" / "tools" / "search_finance_knowledge.py",
)
PROBE_PATH = ROOT / "tools" / "kb_capacity_probe.py"
MIGRATE_PATH = ROOT / "tools" / "migrate_kb_pg.py"

# 共享模块必须公开的最小 API（两种导入方式都要有）
PUBLIC_API = (
    "resolve_backend", "database_url", "vector_dim", "ddl",
    "KbIndexConfigError", "KbIndexUnavailable", "KbIndexSchemaError",
)


def _kb_index_pg():
    from server import kb_index_pg
    return kb_index_pg


def _clean(monkeypatch):
    """清掉可能从外部环境带入的知识库后端配置。"""
    for key in ("KB_INDEX_BACKEND", "KB_INDEX_DATABASE_URL",
                "KB_INDEX_VECTOR_DIM", "STATE_BACKEND", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------- AC5 配置契约

def test_ac5_backend_default_follows_state_backend(monkeypatch):
    """AC5：KB_INDEX_BACKEND 为空时跟随 STATE_BACKEND。"""
    mod = _kb_index_pg()
    _clean(monkeypatch)
    monkeypatch.setenv("STATE_BACKEND", "postgres")
    assert mod.resolve_backend() == "postgres"
    monkeypatch.setenv("STATE_BACKEND", "sqlite")
    assert mod.resolve_backend() == "sqlite"
    monkeypatch.delenv("STATE_BACKEND")
    assert mod.resolve_backend() == "sqlite"


def test_ac5_backend_override_allows_gradual_migration(monkeypatch):
    """AC5：显式设置可覆盖 STATE_BACKEND（灰度窗口）。"""
    mod = _kb_index_pg()
    _clean(monkeypatch)
    monkeypatch.setenv("STATE_BACKEND", "postgres")
    monkeypatch.setenv("KB_INDEX_BACKEND", "sqlite")
    assert mod.resolve_backend() == "sqlite"
    monkeypatch.setenv("STATE_BACKEND", "sqlite")
    monkeypatch.setenv("KB_INDEX_BACKEND", "postgres")
    assert mod.resolve_backend() == "postgres"


def test_ac5_invalid_backend_fail_fast(monkeypatch):
    """AC5：非法后端值 fail-fast，错误文案点名配置项。"""
    mod = _kb_index_pg()
    _clean(monkeypatch)
    monkeypatch.setenv("KB_INDEX_BACKEND", "mysql")
    with pytest.raises(mod.KbIndexConfigError) as exc:
        mod.resolve_backend()
    assert "KB_INDEX_BACKEND" in str(exc.value)


def test_ac5_database_url_fallbacks(monkeypatch):
    """AC5：KB_INDEX_DATABASE_URL 为空回落 DATABASE_URL。"""
    mod = _kb_index_pg()
    _clean(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db:5432/state")
    assert mod.database_url() == "postgresql://u:p@db:5432/state"
    monkeypatch.setenv("KB_INDEX_DATABASE_URL", "postgresql://u:p@db:5432/kb")
    assert mod.database_url() == "postgresql://u:p@db:5432/kb"


def test_ac5_vector_dim_contract(monkeypatch):
    """AC5：向量维度默认 512、可覆盖、非法值 fail-fast。"""
    mod = _kb_index_pg()
    _clean(monkeypatch)
    assert mod.vector_dim() == 512
    monkeypatch.setenv("KB_INDEX_VECTOR_DIM", "768")
    assert mod.vector_dim() == 768
    monkeypatch.setenv("KB_INDEX_VECTOR_DIM", "")
    assert mod.vector_dim() == 512
    for bad in ("0", "-3", "abc"):
        monkeypatch.setenv("KB_INDEX_VECTOR_DIM", bad)
        with pytest.raises(mod.KbIndexConfigError):
            mod.vector_dim()


def test_ac5_sqlite_default_path_unchanged(monkeypatch):
    """AC5：默认配置下 SQLite 索引与检索行为不变。"""
    _clean(monkeypatch)
    from server import config, kb_admin
    from tools import build_kb

    lib = config.KB_HOME / "demo"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "leave.md").write_text(
        "# 离岗管理\n\n长期离岗人员的设备需要回收并登记。\n", encoding="utf-8")
    stats = build_kb.build(lib, embed_fn=None)
    assert stats["chunks"] >= 1
    assert (lib / "kb.db").is_file()
    out = kb_admin.search_preview("demo", "离岗设备", top_k=3, embed_fn=None)
    assert out["mode"] == "bm25"
    assert out["fused"][0]["doc"] == "leave.md"


# ------------------------------------------------- AC2 模块边界与 DDL 形态

def test_ac2_shared_module_exists_and_importable():
    """AC2：共享模块存在且可按 server. 前缀导入。"""
    assert MODULE_PATH.is_file(), "缺少共享模块 server/kb_index_pg.py"
    mod = _kb_index_pg()
    for name in PUBLIC_API:
        assert hasattr(mod, name), f"共享模块缺少公开 API：{name}"


def test_ac2_shared_module_import_boundaries():
    """AC2：模块只依赖标准库/psycopg/numpy，不引 server 与 sqlite3。"""
    assert MODULE_PATH.is_file(), "缺少共享模块 server/kb_index_pg.py"
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    top_level_imports: list[str] = []
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_level_imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                offenders.append(f"相对导入（第 {node.lineno} 行）")
            top_level_imports.append(node.module or "")
    roots = {name.split(".")[0] for name in top_level_imports if name}
    assert "sqlite3" not in roots, "PG 共享模块不得依赖 sqlite3"
    assert "server" not in roots, "共享模块不得 import server"
    assert not offenders, f"共享模块不得使用相对导入：{offenders}"
    # psycopg 必须惰性导入（SQLite 部署/沙箱无 PG 驱动也能 import 本模块）
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""])
            assert not any(n.split(".")[0] == "psycopg" for n in names), \
                "psycopg 只能在函数体内惰性导入"


def test_ac2_dual_import_same_implementation(monkeypatch):
    """AC2：顶层 kb_index_pg 与 server.kb_index_pg 是同一份实现。"""
    assert MODULE_PATH.is_file(), "缺少共享模块 server/kb_index_pg.py"
    monkeypatch.syspath_prepend(str(SERVER))
    sys.modules.pop("kb_index_pg", None)
    top = importlib.import_module("kb_index_pg")
    pkg = importlib.import_module("server.kb_index_pg")
    for name in PUBLIC_API:
        assert hasattr(top, name), f"顶层导入缺少 {name}"
        assert hasattr(pkg, name), f"包内导入缺少 {name}"
    assert Path(top.__file__).resolve() == Path(pkg.__file__).resolve()


def test_ac2_state_schema_not_coupled():
    """AC2：知识库索引 DDL 不进 server/db.py 的 PG_DDL。"""
    from server import db
    assert "kb_chunks" not in db.PG_DDL
    assert "kb_df" not in db.PG_DDL


def test_ac2_ddl_shape(monkeypatch):
    """AC2：DDL 含 pgvector 扩展、固定维度、HNSW 内积与 GIN 倒排。"""
    mod = _kb_index_pg()
    _clean(monkeypatch)
    sql = mod.ddl()
    for frag in ("CREATE EXTENSION IF NOT EXISTS vector",
                 "vector(512)", "vector_ip_ops", "jsonb_path_ops",
                 "kb_chunks", "kb_df", "kb_meta", "kb_doc_fingerprints"):
        assert frag in sql, f"DDL 缺少 {frag}"
    monkeypatch.setenv("KB_INDEX_VECTOR_DIM", "768")
    assert "vector(768)" in mod.ddl()


# ------------------------------------------------ AC6 fail-fast 与错误矩阵

def test_ac6_pg_unreachable_fail_fast():
    """AC6：PG 不可达抛 KbIndexUnavailable，不回退。"""
    mod = _kb_index_pg()
    with pytest.raises(mod.KbIndexUnavailable) as exc:
        mod.connect("postgresql://u:p@127.0.0.1:1/kb", timeout=2.0)
    assert "索引数据库" in str(exc.value) or "不可用" in str(exc.value)


def test_ac6_extension_missing_hint():
    """AC6：pgvector 扩展缺失时给出安装提示。"""
    mod = _kb_index_pg()
    hint = getattr(mod, "EXTENSION_HINT", "")
    assert "pgvector" in hint
    assert "CREATE EXTENSION" in hint


def test_ac6_dim_mismatch_hint(monkeypatch):
    """AC6：meta.dim 与配置维度不一致时提示重建索引。"""
    mod = _kb_index_pg()
    _clean(monkeypatch)
    with pytest.raises(mod.KbIndexSchemaError) as exc:
        mod.assert_dim(256)
    msg = str(exc.value)
    assert "重建" in msg and "256" in msg and "512" in msg
    mod.assert_dim(512)


# ------------------------------------------------------------ AC9 基准旁路

def test_ac9_native_tsquery_is_side_channel():
    """AC9：原生 tsquery 只作基准函数，不混入生产检索路径。"""
    mod = _kb_index_pg()
    assert hasattr(mod, "native_tsquery_candidates")
    for name in ("bm25_candidates", "vector_candidates"):
        assert hasattr(mod, name), f"缺少 {name}"
    source = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for name in ("bm25_candidates", "vector_candidates"):
        target = next(n for n in tree.body
                      if isinstance(n, ast.FunctionDef) and n.name == name)
        body = ast.get_source_segment(source, target) or ""
        assert "to_tsquery" not in body, f"{name} 不得使用 to_tsquery"


# ------------------------------------------------- AC7 包工具与沙箱白名单

@pytest.mark.parametrize("path", PACK_TOOLS, ids=lambda p: p.parent.parent.name)
def test_ac7_pack_tools_have_pg_branch(path):
    """AC7：三包检索工具按 KB_INDEX_BACKEND 分派，且保持自包含。"""
    source = path.read_text(encoding="utf-8")
    assert "KB_INDEX_BACKEND" in source, "包工具缺少后端分派"
    assert "kb_index_pg" in source, "包工具缺少 PG 读取模块"
    # 只检查真实导入语句，docstring 里的说明文字不算
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            assert name.split(".")[0] != "server", f"包工具不得导入 server：{name}"


def test_ac7_custom_tools_whitelist():
    """AC7：psycopg 与 kb_index_pg 进入工具导入白名单。"""
    from server import custom_tools
    assert "psycopg" in custom_tools.TOOL_ALLOWED_MODULES
    assert "kb_index_pg" in custom_tools.TOOL_ALLOWED_MODULES
    assert "kb_index_pg" in custom_tools._TOOL_CONTROLLED_MODULES
    assert "psycopg" not in custom_tools.TOOL_DENIED_MODULES


# ------------------------------------------------------- AC8 容量脚本产物

def test_ac8_capacity_probe_outputs():
    """AC8：容量脚本存在，具备 probe/main 与报告落盘契约。"""
    assert PROBE_PATH.is_file(), "缺少 tools/kb_capacity_probe.py"
    source = PROBE_PATH.read_text(encoding="utf-8")
    assert "def probe(" in source
    assert "def main(" in source
    assert "plan-18.4-kb-capacity" in source
    assert ".json" in source and ".md" in source


def test_ac8_migrate_tool_contract():
    """AC4/AC8：迁移脚本具备 --dry-run 与前置校验。"""
    assert MIGRATE_PATH.is_file(), "缺少 tools/migrate_kb_pg.py"
    source = MIGRATE_PATH.read_text(encoding="utf-8")
    assert "--dry-run" in source
    assert "fingerprint_version" in source
    assert "def precheck(" in source

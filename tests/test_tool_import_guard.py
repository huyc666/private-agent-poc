# check_tool_imports 的 import 白名单测试（v0.48.0 P0）
"""三态语义：

- strict=False（存量包扫描期体检）：只查拒绝表与危险调用；
- strict=True（write_custom_tool / write_pack_from_spec / create_pack）：
  白名单制 + os 属性收窄 + sys.path 写入禁止。
"""
from server import config, custom_tools


def _v(code: str, strict: bool = False) -> list[str]:
    return custom_tools.check_tool_imports(code, strict=strict)


def test_non_strict_allows_unlisted_stdlib():
    code = "import numpy\nimport sys\nimport os\nos.path.join('a', 'b')\n"
    assert _v(code, strict=False) == []


def test_non_strict_denies_denylist():
    for mod in ("server", "tools", "subprocess", "ctypes", "shutil", "importlib"):
        assert any("禁止模块" in m for m in _v(f"import {mod}\n"))
        assert any("禁止模块" in m for m in _v(f"from {mod} import x\n"))


def test_denies_dynamic_execution_calls():
    for call in ("__import__('os')", "eval('1')", "exec('1')",
                 "compile('1','','exec')", "getattr(os, 'system')"):
        assert any("禁止调用" in m for m in _v(f"{call}\n"))
        assert any("禁止调用" in m for m in _v(f"{call}\n", strict=True))
    assert any("禁止模块" in m for m in _v("import importlib\n", strict=False))


def test_strict_allows_whitelist():
    code = ("import json\nimport os\nimport re\nfrom datetime import datetime\n"
            "from urllib.parse import quote\n"
            "os.environ.get('X', '1')\nos.getenv('Y')\n")
    assert _v(code, strict=True) == []


def test_strict_denies_unlisted():
    for mod in ("numpy", "sqlite3", "fastembed", "sys", "requests"):
        assert any("不在允许清单" in m for m in _v(f"import {mod}\n", strict=True))


def test_strict_denies_os_attributes_beyond_env_read():
    for attr in ("os.system('x')", "os.remove('x')", "os.getcwd()",
                 "os.path.join('a','b')", "os.listdir('.')"):
        assert any("os." in m for m in _v(f"import os\n{attr}\n", strict=True))


def test_strict_denies_sys_path_writes():
    for stmt in ("sys.path.append('x')", "sys.path.insert(0, 'x')",
                 "sys.path = ['x']"):
        # sys 本身不在白名单即已拒绝；把 sys 加进临时白名单验证属性级拦截
        config.SANDBOX_TOOL_ALLOWED_MODULES.add("sys")
        try:
            assert any("sys.path" in m
                       for m in _v(f"import sys\n{stmt}\n", strict=True))
        finally:
            config.SANDBOX_TOOL_ALLOWED_MODULES.discard("sys")


def test_strict_extra_allowlist_from_config():
    config.SANDBOX_TOOL_ALLOWED_MODULES.add("numpy")
    try:
        assert _v("import numpy\n", strict=True) == []
    finally:
        config.SANDBOX_TOOL_ALLOWED_MODULES.discard("numpy")


def test_validate_tool_code_strict_integration():
    bad = ('import subprocess\ndef demo_tool() -> str:\n'
           '    """d"""\n    return "x"\n')
    unlisted = ('import numpy\ndef demo_tool() -> str:\n'
                '    """d"""\n    return "x"\n')
    good = ('import os\ndef demo_tool() -> str:\n'
            '    """d"""\n    return os.environ.get("T", "0")\n')
    # 拒绝表两种模式都拒；白名单外的模块只在 strict=True 时拒（向后兼容）
    assert "import 校验" in custom_tools.validate_tool_code("demo_tool", bad)
    assert custom_tools.validate_tool_code("demo_tool", unlisted) is None
    assert "import 校验" in custom_tools.validate_tool_code(
        "demo_tool", unlisted, strict=True)
    assert custom_tools.validate_tool_code("demo_tool", good, strict=True) is None


def test_syntax_error_reported():
    assert _v("def broken(:\n") == ["Python 语法错误，无法解析 import"]


# ---------------------------------------------------------------- P1：KB 包本地执行

def test_sandbox_local_packs_only_allowed_in_mock_mode(tmp_path, monkeypatch):
    """v0.66：本地包白名单只保留在 Mock 开发模式，真实模式强制走沙箱。"""
    tool_file = tmp_path / "echo_tool.py"
    tool_file.write_text(
        'def echo_tool(x: str = "") -> str:\n'
        '    """回显。"""\n'
        '    return x\n', encoding="utf-8")
    monkeypatch.setattr(custom_tools, "exec_mode", lambda: "sandbox")
    monkeypatch.setattr(config, "SANDBOX_LOCAL_PACKS", {"kb-demo"})
    # Mock 模式：命中白名单不触碰沙箱即构建成功（本地导入执行）
    monkeypatch.setattr(config, "MOCK_LLM", True)
    tool = custom_tools.build_tool(tool_file, pack="kb-demo")
    assert tool is not None
    assert tool.func("ok") == "ok"
    # 真实模式：即使命中白名单也不得在主进程执行，必须走沙箱构建路径
    monkeypatch.setattr(config, "MOCK_LLM", False)
    seen = {}

    def _no_signature(_path):
        raise AssertionError("真实模式不应走本地构建")

    def _sandbox_tool(meta, pack="", env=None, code=""):
        seen["pack"] = pack
        return "sandbox-tool"

    monkeypatch.setattr(custom_tools, "_extract_signature",
                        lambda _p: {"name": "echo_tool", "description": "回显",
                                    "params": []})
    monkeypatch.setattr(custom_tools, "_make_sandbox_tool", _sandbox_tool)
    monkeypatch.setattr(custom_tools, "make_local_tool", _no_signature)
    assert custom_tools.build_tool(tool_file, pack="kb-demo") == "sandbox-tool"
    assert seen["pack"] == "kb-demo"
    # 未命中白名单：沙箱模式下按原逻辑走签名提取
    monkeypatch.setattr(config, "SANDBOX_LOCAL_PACKS", set())
    monkeypatch.setattr(custom_tools, "_extract_signature", lambda p: None)
    assert custom_tools.build_tool(tool_file, pack="other-pack") is None

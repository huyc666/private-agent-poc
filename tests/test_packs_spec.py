"""write_pack_from_spec（v0.48.0）：按 spec 落包 / 上限与校验 / 原子换名。"""
import json
import os

import pytest
import yaml

from server import packs


def _valid_tool(name="demo_tool", code=None):
    return {"name": name, "code": code or (
        f'def {name}(x: str = "") -> str:\n'
        f'    """演示"""\n'
        f'    return x\n')}


def _valid_spec(**over):
    spec = {
        "name": "spec-demo",
        "description": "spec 落包演示",
        "prompt": "你是演示助手。",
        "permissions": ["read_data"],
        "env": {"SPEC_THRESHOLD": "100"},
        "requires_env": [],
        "tools": [_valid_tool()],
        "skills": [{"name": "demo-skill", "description": "演示技能",
                    "instructions": "按步骤执行。"}],
        "draft_id": "draft-abc",
    }
    spec.update(over)
    return spec


@pytest.fixture
def packs_dir(tmp_path, monkeypatch):
    d = tmp_path / "packs"
    d.mkdir()
    monkeypatch.setattr(packs.config, "PACKS_DIR", d)
    packs.invalidate_scan_cache()
    yield d
    packs.invalidate_scan_cache()


def test_write_pack_ok(packs_dir):
    msg = packs.write_pack_from_spec(_valid_spec())
    assert "已落包" in msg
    pdir = packs_dir / "spec-demo"
    m = yaml.safe_load((pdir / "pack.yaml").read_text(encoding="utf-8"))
    assert m["name"] == "spec-demo"
    assert m["tools"] == ["tools/demo_tool.py"]
    assert m["skills"] == ["skills/demo-skill"]
    assert m["env"] == {"SPEC_THRESHOLD": "100"}
    assert (pdir / "prompt.md").read_text(encoding="utf-8").strip() == "你是演示助手。"
    assert (pdir / "tools" / "demo_tool.py").is_file()
    assert (pdir / "skills" / "demo-skill" / "SKILL.md").is_file()
    # 多工具多技能
    msg2 = packs.write_pack_from_spec(_valid_spec(
        name="spec-multi",
        tools=[_valid_tool("t1"), _valid_tool("t2"), _valid_tool("t3")],
        skills=[{"name": "s1", "description": "d", "instructions": "i"},
                {"name": "s2", "description": "d", "instructions": "i"}]))
    assert "3 工具 / 2 技能" in msg2


def test_write_pack_invalid_name(packs_dir):
    assert "落包失败" in packs.write_pack_from_spec(_valid_spec(name="Bad_Name"))
    assert not (packs_dir / "Bad_Name").exists()


def test_write_pack_exists(packs_dir):
    (packs_dir / "spec-demo").mkdir()
    assert "已存在" in packs.write_pack_from_spec(_valid_spec())


def test_write_pack_rejects_bad_tool_code(packs_dir):
    bad = _valid_tool(code="import subprocess\ndef t() -> str:\n"
                           '    """x"""\n    return "x"\n')
    msg = packs.write_pack_from_spec(_valid_spec(tools=[bad]))
    assert "未通过校验" in msg
    assert "import 校验" in msg
    assert not (packs_dir / "spec-demo").exists()


def test_write_pack_limits(packs_dir):
    tools = [_valid_tool(f"t{i}") for i in range(packs.SPEC_MAX_TOOLS + 1)]
    assert "超过上限" in packs.write_pack_from_spec(_valid_spec(tools=tools))
    env = {f"K{i}": "v" for i in range(packs.SPEC_MAX_ENV_KEYS + 1)}
    assert "超过上限" in packs.write_pack_from_spec(_valid_spec(env=env))
    assert "非法变量名" in packs.write_pack_from_spec(
        _valid_spec(env={"1BAD": "v"}))
    dup = [_valid_tool("dup"), _valid_tool("dup")]
    assert "重复" in packs.write_pack_from_spec(_valid_spec(tools=dup))


def test_write_pack_atomic_no_partial(packs_dir, monkeypatch):
    """写入中途失败 → 清理临时目录，packs/ 下无半成品。"""
    from pathlib import Path
    real_write = Path.write_text
    state = {"n": 0}

    def flaky(self, *a, **kw):
        if self.parent.parent == packs_dir and self.name != "pack.yaml":
            state["n"] += 1
            if state["n"] == 1:
                raise OSError("模拟写盘失败")
        return real_write(self, *a, **kw)

    monkeypatch.setattr(Path, "write_text", flaky)
    msg = packs.write_pack_from_spec(_valid_spec())
    assert "未产生半成品" in msg
    assert not (packs_dir / "spec-demo").exists()
    leftovers = [p for p in packs_dir.iterdir()]
    assert leftovers == [], f"残留临时目录: {leftovers}"


def test_write_pack_scan_visible(packs_dir):
    packs.write_pack_from_spec(_valid_spec())
    packs.invalidate_scan_cache()
    names = {p["name"] for p in packs.scan_packs()}
    assert "spec-demo" in names


# ---------------------------------------------------------------- v0.49.0

def test_read_pack_as_spec_roundtrip(packs_dir):
    original = _valid_spec(draft_id="")
    assert "已落包" in packs.write_pack_from_spec(original)
    spec = packs.read_pack_as_spec("spec-demo")
    assert spec["name"] == "spec-demo"
    assert spec["description"] == original["description"]
    assert spec["prompt"] == original["prompt"]
    assert spec["permissions"] == ["read_data"]
    assert spec["env"] == {"SPEC_THRESHOLD": "100"}
    assert spec["tools"][0]["name"] == "demo_tool"
    assert "def demo_tool" in spec["tools"][0]["code"]
    assert spec["skills"][0]["name"] == "demo-skill"
    assert spec["skills"][0]["description"] == "演示技能"
    assert spec["skills"][0]["instructions"] == "按步骤执行。"
    with pytest.raises(ValueError):
        packs.read_pack_as_spec("missing")


def test_write_pack_overwrite(packs_dir):
    assert "已落包" in packs.write_pack_from_spec(_valid_spec())
    old_tool = packs_dir / "spec-demo" / "tools" / "demo_tool.py"
    assert "return x" in old_tool.read_text(encoding="utf-8")
    new_spec = _valid_spec(
        prompt="更新后的提示词",
        env={"SPEC_THRESHOLD": "200"},
        tools=[_valid_tool("demo_tool",
              'def demo_tool(x: str = "") -> str:\n'
              '    """更新"""\n    return "updated"\n')])
    msg = packs.write_pack_from_spec(new_spec, overwrite=True)
    assert "已更新" in msg
    manifest = yaml.safe_load(
        (packs_dir / "spec-demo" / "pack.yaml").read_text(encoding="utf-8"))
    assert manifest["env"]["SPEC_THRESHOLD"] == "200"
    assert (packs_dir / "spec-demo" / "prompt.md").read_text(
        encoding="utf-8").strip() == "更新后的提示词"
    assert "updated" in old_tool.read_text(encoding="utf-8")
    assert not [p for p in packs_dir.iterdir()
                if p.name.startswith((".tmp-", ".bak-"))]


def test_write_pack_overwrite_rollback(packs_dir, monkeypatch):
    assert "已落包" in packs.write_pack_from_spec(_valid_spec())
    old_prompt = packs_dir / "spec-demo" / "prompt.md"
    old_tool = packs_dir / "spec-demo" / "tools" / "demo_tool.py"
    before = (old_prompt.read_text(encoding="utf-8"),
              old_tool.read_text(encoding="utf-8"))
    real_replace = os.replace
    calls = []

    def fake_replace(src, dst):
        calls.append((str(src), str(dst)))
        if len(calls) == 2:
            raise OSError("模拟换名失败")
        return real_replace(src, dst)

    monkeypatch.setattr(packs.os, "replace", fake_replace)
    msg = packs.write_pack_from_spec(_valid_spec(prompt="不应生效"),
                                     overwrite=True)
    assert "写入异常" in msg
    packs.invalidate_scan_cache()
    after = (old_prompt.read_text(encoding="utf-8"),
             old_tool.read_text(encoding="utf-8"))
    assert after == before
    assert not [p for p in packs_dir.iterdir()
                if p.name.startswith((".tmp-", ".bak-"))]


def test_write_pack_copies_formula_helper(packs_dir):
    code = (
        "from formula_eval import evaluate\n\n"
        "def calc_demo(amount: float = 0, limit: float = 0, "
        "headcount: float = 1) -> str:\n"
        '    """计算超标金额。"""\n'
        "    return str(evaluate('amount - limit * headcount', "
        "{'amount': amount, 'limit': limit, 'headcount': headcount}))\n")
    msg = packs.write_pack_from_spec(_valid_spec(tools=[
        {"name": "calc_demo", "code": code}]))
    assert "已落包" in msg
    pdir = packs_dir / "spec-demo"
    helper = pdir / "tools" / "formula_eval.py"
    assert helper.is_file()
    manifest = yaml.safe_load((pdir / "pack.yaml").read_text(encoding="utf-8"))
    assert manifest["tools"] == ["tools/calc_demo.py"]

    from server import custom_tools
    tool = custom_tools.make_local_tool(pdir / "tools" / "calc_demo.py")
    assert tool is not None
    assert tool.invoke({"amount": 2000, "limit": 150,
                        "headcount": 10}) == "500.0"


def test_write_pack_rejects_formula_helper_name(packs_dir):
    msg = packs.write_pack_from_spec(_valid_spec(
        tools=[_valid_tool("formula_eval")]))
    assert "保留名" in msg
    assert not (packs_dir / "spec-demo").exists()


def _rule_models():
    return [{"id": "m1", "purpose": "覆盖率预警", "thresholds": [{
        "name": "cov", "env": "SPEC_THRESHOLD",
        "expr": "cov < SPEC_THRESHOLD", "op": "<",
        "status": "provided",
        "source_quote": "余额覆盖率低于 120% 触发预警",
    }], "formulas": []}]


def test_write_pack_persists_rule_models(packs_dir):
    models = _rule_models()
    assert "已落包" in packs.write_pack_from_spec(_valid_spec(models=models))
    pdir = packs_dir / "spec-demo"
    stored = json.loads((pdir / "rules.json").read_text(encoding="utf-8"))
    assert stored == {"version": 1, "models": models}
    manifest = yaml.safe_load((pdir / "pack.yaml").read_text(encoding="utf-8"))
    assert "rules.json" not in (manifest.get("tools") or [])
    assert packs.read_pack_as_spec("spec-demo")["models"] == models


def test_write_pack_backfills_env_from_threshold_value(packs_dir):
    models = _rule_models()
    models[0]["thresholds"][0]["value"] = "150"
    spec = _valid_spec(env={}, models=models)
    assert "已落包" in packs.write_pack_from_spec(spec)
    manifest = yaml.safe_load(
        (packs_dir / "spec-demo" / "pack.yaml").read_text(encoding="utf-8"))
    assert manifest["env"] == {"SPEC_THRESHOLD": "150"}
    stored = json.loads(
        (packs_dir / "spec-demo" / "rules.json").read_text(encoding="utf-8"))
    assert stored["models"][0]["thresholds"][0]["value"] == "150"


def test_overwrite_rejects_rule_model_loss(packs_dir):
    assert "已落包" in packs.write_pack_from_spec(
        _valid_spec(models=_rule_models()))
    msg = packs.write_pack_from_spec(_valid_spec(models=[]), overwrite=True)
    assert "拒绝静默删除" in msg and "规则模型" in msg
    assert (packs_dir / "spec-demo" / "rules.json").is_file()

    empty_thresholds = [{"id": "m1", "thresholds": [], "formulas": []}]
    msg2 = packs.write_pack_from_spec(
        _valid_spec(models=empty_thresholds), overwrite=True)
    assert "未包含任何规则阈值" in msg2

    (packs_dir / "spec-demo" / "rules.json").write_text(
        "{broken", encoding="utf-8")
    msg3 = packs.write_pack_from_spec(
        _valid_spec(models=_rule_models()), overwrite=True)
    assert "解析失败" in msg3 and "拒绝覆盖" in msg3

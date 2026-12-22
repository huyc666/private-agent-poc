"""旧包兼容迁移：legacy 规则、helper 补齐与复检。"""
import json

import pytest

from server import pack_draft, pack_migration, packs


def _make_pack(root, name="legacy-pack", env=None, with_tool=False):
    pack_dir = root / name
    pack_dir.mkdir(parents=True)
    lines = [
        f"name: {name}",
        "version: 1.0.0",
        "description: 旧包迁移测试",
        'core_version: ">=0.17.0"',
        "permissions: []",
        "requires_env: []",
        "requires_modules: []",
        "env:",
    ]
    for key, value in (env or {}).items():
        lines.append(f'  {key}: "{value}"')
    lines.append("tools:")
    if with_tool:
        tool = pack_dir / "tools" / "demo.py"
        tool.parent.mkdir(parents=True)
        tool.write_text(
            "def demo(text: str = '') -> str:\n"
            '    """演示工具。"""\n'
            "    return text\n",
            encoding="utf-8")
        lines.append("  - tools/demo.py")
    lines += ["skills: []", "prompt: prompt.md"]
    (pack_dir / "pack.yaml").write_text("\n".join(lines) + "\n",
                                        encoding="utf-8")
    (pack_dir / "prompt.md").write_text("旧包提示词\n", encoding="utf-8")
    return pack_dir


@pytest.fixture
def packs_root(tmp_path, monkeypatch):
    root = tmp_path / "packs"
    root.mkdir()
    monkeypatch.setattr(packs.config, "PACKS_DIR", root)
    return root


def test_build_legacy_models_registers_numeric_env_only():
    models = pack_migration.build_legacy_models({
        "LIMIT_A": "10", "LIMIT_B": "2.5", "MODE": "strict", "EMPTY": "",
    })
    assert len(models) == 1
    model = models[0]
    assert model["id"] == "legacy-env"
    rows = {t["env"]: t for t in model["thresholds"]}
    assert set(rows) == {"LIMIT_A", "LIMIT_B"}
    assert rows["LIMIT_A"]["value"] == "10"
    assert rows["LIMIT_A"]["status"] == "legacy"
    assert rows["LIMIT_A"]["expr"] is None
    assert rows["LIMIT_B"]["value"] == "2.5"


def test_migrate_pack_writes_rules_and_helper_idempotent(packs_root):
    _make_pack(packs_root, env={"LIMIT_A": "10", "MODE": "strict"},
               with_tool=True)
    first = pack_migration.migrate_pack("legacy-pack")
    assert first["changed"] == ["rules.json", "tools/formula_eval.py"]
    assert first["verify"]["ok"] is True
    rules = json.loads((packs_root / "legacy-pack" / "rules.json")
                       .read_text(encoding="utf-8"))
    assert rules["models"][0]["thresholds"][0]["env"] == "LIMIT_A"
    assert "def evaluate" in (packs_root / "legacy-pack" / "tools"
                              / "formula_eval.py").read_text(encoding="utf-8")

    second = pack_migration.migrate_pack("legacy-pack")
    assert second["changed"] == []
    assert "rules.json 已存在" in second["skipped"]


def test_migrate_pack_does_not_overwrite_existing_rules(packs_root):
    pack_dir = _make_pack(packs_root, env={"LIMIT_A": "10"})
    original = {"version": 1, "models": [{"id": "manual", "thresholds": []}]}
    (pack_dir / "rules.json").write_text(
        json.dumps(original), encoding="utf-8")
    result = pack_migration.migrate_pack("legacy-pack")
    assert "rules.json 已存在" in result["skipped"]
    assert json.loads((pack_dir / "rules.json").read_text(
        encoding="utf-8")) == original


def test_scan_reports_missing_artifacts(packs_root):
    _make_pack(packs_root, env={"LIMIT_A": "10"}, with_tool=True)
    before = pack_migration.scan_packs()[0]
    assert before["has_rules"] is False
    assert before["has_helper"] is False
    assert before["numeric_env_keys"] == 1
    pack_migration.migrate_pack("legacy-pack")
    after = pack_migration.scan_packs()[0]
    assert after["has_rules"] is True
    assert after["has_helper"] is True


def test_verify_legacy_pack_skips_g2_g4(packs_root):
    _make_pack(packs_root, env={"LIMIT_A": "10"}, with_tool=True)
    pack_migration.migrate_pack("legacy-pack")
    result = pack_migration.verify_pack("legacy-pack")
    assert result["ok"] is True
    assert result["gates"]["G1"]["status"] == "pass"
    assert result["gates"]["G2"]["status"] == "skipped"
    assert result["gates"]["G3"]["status"] == "pass"
    assert result["gates"]["G4"]["status"] == "skipped"
    assert result["gates"]["G5"]["status"] == "pass"


def test_legacy_code_gate_uses_denial_table_not_whitelist(packs_root):
    pack_dir = _make_pack(packs_root, with_tool=True)
    (pack_dir / "tools" / "demo.py").write_text(
        "import numpy\n\ndef demo(text: str = '') -> str:\n"
        "    return text\n", encoding="utf-8")
    pack_migration.migrate_pack("legacy-pack")
    result = pack_migration.verify_pack("legacy-pack")
    assert result["gates"]["G3"]["status"] == "pass"


def test_legacy_rules_roundtrip_through_pack_update(packs_root):
    pack_dir = _make_pack(packs_root, env={"LIMIT_A": "10"}, with_tool=True)
    pack_migration.migrate_pack("legacy-pack")
    (pack_dir / "tools" / "demo.py").write_text(
        "import numpy\n\n\ndef demo(text: str = '') -> str:\n"
        '    """演示工具。"""\n'
        "    return text\n", encoding="utf-8")
    spec = packs.read_pack_as_spec("legacy-pack")
    spec["description"] = "更新后的描述"
    out = packs.write_pack_from_spec(spec, overwrite=True)
    assert "已更新" in out, out
    reread = packs.read_pack_as_spec("legacy-pack")
    threshold = reread["models"][0]["thresholds"][0]
    assert threshold["status"] == "legacy"
    assert threshold["env"] == "LIMIT_A"
    assert reread["env"]["LIMIT_A"] == "10"


def test_legacy_update_allows_large_code_and_many_tools(packs_root):
    _make_pack(packs_root, env={"LIMIT_A": "10"}, with_tool=True)
    spec = packs.read_pack_as_spec("legacy-pack")
    spec["tools"][0]["code"] += "\n# " + "x" * 25_000 + "\n"
    for i in range(2, 5):
        spec["tools"].append({
            "name": f"demo_{i}",
            "code": (f"def demo_{i}(text: str = '') -> str:\n"
                     '    """演示工具。"""\n'
                     "    return text\n"),
        })
    out = packs.write_pack_from_spec(spec, overwrite=True)
    assert "已更新" in out, out
    assert packs.is_legacy_pack("legacy-pack") is True
    rules = json.loads((packs_root / "legacy-pack" / "rules.json").read_text(
        encoding="utf-8"))
    assert rules["source"] == "pack.yaml:env"
    assert rules["models"] == []


def test_postprocess_preserves_legacy_threshold_and_env():
    base = {"env": {"LIMIT_A": "10"},
            "models": pack_migration.build_legacy_models({"LIMIT_A": "10"})}
    spec = {
        "name": "legacy-pack",
        "env": {},
        "models": [{
            "id": "legacy-env",
            "thresholds": [{"name": "LIMIT_A", "env": "LIMIT_A",
                            "value": "10", "status": "legacy"}],
        }],
    }
    out, gaps = pack_draft._postprocess_spec(spec, "", base)
    assert gaps == []
    assert out["env"]["LIMIT_A"] == "10"
    threshold = out["models"][0]["thresholds"][0]
    assert threshold["status"] == "legacy"
    assert threshold["expr"] is None
    assert pack_draft._env_consistency_issues(out) == []


def test_postprocess_handles_provided_before_legacy():
    doc = "工作餐人均标准为 180 元。"
    spec = {
        "models": [{
            "id": "rules",
            "thresholds": [
                {"name": "工作餐人均", "env": "MEAL_LIMIT", "value": 180,
                 "expr": "180", "op": "<=", "status": "provided",
                 "source_quote": doc},
                {"name": "既有标准", "env": "OLD_LIMIT", "value": 10,
                 "expr": None, "op": None, "status": "legacy",
                 "source_quote": "pack.yaml: env.OLD_LIMIT"},
            ],
        }],
        "env": {"OLD_LIMIT": "10"},
    }
    out, gaps = pack_draft._postprocess_spec(spec, pack_draft._norm_ws(doc))
    assert gaps == []
    assert out["env"]["MEAL_LIMIT"] == "180"
    assert out["env"]["OLD_LIMIT"] == "10"
    assert [t["status"] for t in out["models"][0]["thresholds"]] == [
        "provided", "legacy"]


def test_legacy_gates_allow_pack_shape_and_denied_only_imports():
    code = ("import requests\n\n\ndef demo(text: str = '') -> str:\n"
            '    """演示工具。"""\n'
            "    return text\n")
    spec = {
        "name": "legacy-pack",
        "description": "旧包",
        "env": {"LIMIT_A": "10"},
        "models": [{"id": "legacy-env", "thresholds": [{
            "name": "LIMIT_A", "env": "LIMIT_A", "value": 10,
            "expr": None, "op": None, "status": "legacy"}]}],
        "tools": [{"name": f"demo_{i}", "code": code} for i in range(4)],
        "skills": [],
    }
    gates = pack_draft.run_gates(spec, "", legacy=True)
    assert gates["G1"]["status"] == "pass"
    assert gates["G3"]["status"] == "pass"
    assert gates["G4"]["status"] == "skipped"
    assert pack_draft.run_gates(spec, "")["G3"]["status"] == "fail"


def test_approval_summary_marks_legacy_threshold():
    spec = {
        "name": "legacy-pack",
        "description": "旧包",
        "env": {"LIMIT_A": "10"},
        "models": pack_migration.build_legacy_models({"LIMIT_A": "10"}),
        "tools": [],
        "skills": [],
    }
    summary = pack_draft.build_approval_summary(spec, [], {
        "G1": {"status": "pass"}, "G2": {"status": "skipped"},
        "G3": {"status": "pass"}, "G4": {"status": "skipped"},
        "G5": {"status": "pass"},
    })
    assert "既有配置项" in summary
    assert "LIMIT_A" in summary

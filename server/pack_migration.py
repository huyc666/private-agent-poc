# 既有领域包兼容迁移（v0.55.0）
"""把旧包的 pack.yaml env 默认值迁移为 legacy 规则条目。

legacy 条目只登记「配置键 + 默认数值」，不猜判定表达式。G2 不要求
source_quote，G5 跳过无 expr 的条目；更新草稿仍能按 env 键逐项对比旧值。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from pathlib import Path

from . import custom_tools, packs, packsign

LEGACY_MODEL_ID = "legacy-env"
LEGACY_MODEL_NAME = "既有环境变量阈值"
HELPER_NAME = "formula_eval.py"
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{secrets.token_hex(3)}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def build_legacy_models(env: dict) -> list[dict]:
    """按 env 键排序生成一个 legacy 模型；无有效数值时返回空列表。"""
    thresholds = []
    for key in sorted(env or {}):
        if not ENV_KEY_RE.match(str(key)):
            continue
        number = packs._threshold_number((env or {}).get(key))
        if number is None:
            continue
        thresholds.append({
            "name": str(key),
            "env": str(key),
            "value": number,
            "expr": None,
            "op": None,
            "status": "legacy",
            "source_quote": f"pack.yaml: env.{key}",
        })
    if not thresholds:
        return []
    return [{
        "id": LEGACY_MODEL_ID,
        "name": LEGACY_MODEL_NAME,
        "description": "由兼容迁移从 pack.yaml 的 env 默认值登记；只含数值，"
                       "不含判定表达式，G5 不参与公式复算。",
        "thresholds": thresholds,
    }]


def _pack_dir(name: str) -> Path | None:
    name = str(name or "").strip().lower()
    if not packs.NAME_PATTERN.match(name):
        return None
    path = packs._packs_dir() / name
    return path if path.is_dir() else None


def scan_packs() -> list[dict]:
    """返回每个包的迁移状态；不写文件。"""
    rows = []
    base = packs._packs_dir()
    if not base.is_dir():
        return rows
    for path in sorted(p for p in base.iterdir() if p.is_dir()):
        info = packs._parse_pack(path)
        env = info.get("env") or {}
        models = build_legacy_models(env)
        tools = info.get("tools") or []
        rows.append({
            "name": path.name,
            "status": info.get("status"),
            "error": info.get("error", ""),
            "has_rules": (path / "rules.json").is_file(),
            "has_helper": (path / "tools" / HELPER_NAME).is_file(),
            "env_keys": len(env),
            "numeric_env_keys": len(models[0]["thresholds"]) if models else 0,
            "tool_count": len(tools),
        })
    return rows


def gate_legacy_structure(spec: dict) -> dict:
    """旧包结构检查：不套用文档生成的工具/技能/代码体积上限。"""
    issues = []
    name = str(spec.get("name") or "")
    if not packs.NAME_PATTERN.match(name):
        issues.append(f"包名 {name!r} 非法")
    if not str(spec.get("description") or "").strip():
        issues.append("description 为空")
    env = spec.get("env")
    if not isinstance(env, dict):
        issues.append("env 不是键值结构")
    else:
        for key in env:
            if not ENV_KEY_RE.match(str(key)):
                issues.append(f"env 变量名非法: {key}")
    for key in ("tools", "skills", "models"):
        if not isinstance(spec.get(key), list):
            issues.append(f"{key} 不是数组")
    return {"status": "pass" if not issues else "fail", "issues": issues}


def gate_legacy_code(spec: dict) -> dict:
    """旧包代码检查：只查拒绝表，不套用文档生成的 import 白名单。"""
    issues = []
    for tool in (spec.get("tools") or []):
        if not isinstance(tool, dict):
            continue
        errs = custom_tools.check_tool_imports(
            str(tool.get("code") or ""), strict=False)
        issues.extend(f"{tool.get('name')}: {err}" for err in errs)
    return {"status": "pass" if not issues else "fail", "issues": issues}


def verify_pack(name: str) -> dict:
    """复检迁移后的包：G1/G3/G5 实跑，G2/G4 说明不适用原因。"""
    from . import pack_draft

    try:
        spec = packs.read_pack_as_spec(name)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "gates": {}}
    gates = {
        "G1": gate_legacy_structure(spec),
        "G2": {"status": "skipped", "issues": ["旧包无源文档，G2 溯源不适用"]},
        "G3": gate_legacy_code(spec),
        "G4": {"status": "skipped",
               "issues": ["旧包工具需要业务输入，迁移不复跑 G4"]},
        "G5": pack_draft.gate_formula(spec),
    }
    ok = not any((g or {}).get("status") == "fail" for g in gates.values())
    return {
        "ok": ok,
        "gates": gates,
        "models": len(spec.get("models") or []),
        "thresholds": sum(
            len(m.get("thresholds") or []) for m in spec.get("models") or []
            if isinstance(m, dict)),
    }


def migrate_pack(name: str, *, write_rules: bool = True,
                 write_helper: bool = True) -> dict:
    """迁移单个包；幂等，已有 rules.json 或 helper 时不覆盖。"""
    path = _pack_dir(name)
    if path is None:
        return {"name": name, "changed": [], "skipped": [],
                "error": "包名非法或目录不存在"}
    info = packs._parse_pack(path)
    if info.get("status") != "ok":
        return {"name": path.name, "changed": [], "skipped": [],
                "error": info.get("error") or "包当前不可用"}
    changed: list[str] = []
    skipped: list[str] = []
    rules_file = path / "rules.json"
    helper_file = path / "tools" / HELPER_NAME
    if write_rules:
        if rules_file.is_file():
            skipped.append("rules.json 已存在")
        else:
            models = build_legacy_models(info.get("env") or {})
            if not models:
                skipped.append("没有可登记的数值 env")
            else:
                _atomic_write(rules_file, json.dumps(
                    {"version": 1, "source": "pack.yaml:env", "models": models},
                    ensure_ascii=False, indent=1) + "\n")
                changed.append("rules.json")
    if write_helper:
        if helper_file.is_file():
            skipped.append(f"tools/{HELPER_NAME} 已存在")
        elif not (info.get("tools") or []):
            skipped.append("包内没有工具")
        else:
            helper_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(__file__).with_name(HELPER_NAME), helper_file)
            changed.append(f"tools/{HELPER_NAME}")
    if changed and packsign.is_enforced():
        try:
            packsign.sign_pack_files(path)
            changed.append("signature")
        except OSError:
            skipped.append("签名失败（包资源读取异常）")
    if changed:
        packs.invalidate_scan_cache()
    return {
        "name": path.name,
        "changed": changed,
        "skipped": skipped,
        "verify": verify_pack(path.name),
    }

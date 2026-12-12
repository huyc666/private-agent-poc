"""文档转领域包草稿流水线（v0.48.0）：生成 → 五道门 → 预览 → 确认落包 / 放弃。

入口：对话工具 draft_pack_from_doc（doc_path 指向 uploads/ 或相对工作区路径，
或 doc_text 直接粘贴），生成草稿 JSON 落 PACK_DRAFTS_DIR；preview_pack_draft
渲染 Markdown 预览；confirm_pack_draft 走审批后 packs.write_pack_from_spec
落包；discard_pack_draft 放弃。控制台「包草稿」页签复用同一组函数。
"""
import ast
import difflib
import hashlib
import json
import logging
import re
import time
from pathlib import Path

from . import (approval, audit, auth, config, custom_tools, formula_eval, packs,
               usage)
from .state import STATE

logger = logging.getLogger(__name__)

DRAFT_ID_PATTERN = re.compile(r"^pkd-[a-f0-9]{16}$")

_GEN_SYSTEM = (
    "你是领域包生成器。阅读用户给出的业务文档，产出一个领域包 spec（JSON）。\n"
    "只输出一个 ```json 代码块，不要输出其他内容。schema：\n"
    "{\n"
    '  "name": "kebab-case 包名",\n'
    '  "description": "一句话说明包做什么（展示给模型判断何时使用）",\n'
    '  "prompt": "角色提示词（给模型的系统提示，须自包含关键阈值、公式与审批规则）",\n'
    '  "permissions": ["read_data"],\n'
    '  "models": [{"id": "模型id", "purpose": "用途",\n'
    '    "thresholds": [{"name": "参数名", "env": "环境变量名或null",\n'
    '      "value": "文档给出的数值（provided 必填）",\n'
    '      "expr": "表达式", "op": "比较符", "status": "provided|derived|missing",\n'
    '      "source_quote": "文档原文片段"}],\n'
    '    "formulas": [{"name": "公式名", "expr": "表达式",\n'
    '      "status": "derived|missing", "source_quote": "文档原文"}]}],\n'
    '  "tools": [{"name": "snake_case", "code": "完整 Python 源码"}],\n'
    '  "skills": [{"name": "kebab-case", "description": "...",\n'
    '    "instructions": "操作指令"}]\n'
    "}\n"
    "硬规则：\n"
    "1. 阈值三态：文档直接给出数值 → provided（必须有 "
    "env/value/expr/op/source_quote）；value 只写数值本身，不带单位，"
    "env 的值必须等于该数值；\n"
    "   由其他条件推导 → derived（env 必须为 null，参数须在工具字段暴露）；\n"
    "   文档没给 → missing（进 gaps，不编造数值）。\n"
    "   常量比较阈值（如「结果大于 0」）属于 derived：expr/op 保留比较口径，"
    "env 为 null，不要标 provided。\n"
    "2. source_quote 必须逐字摘自文档原文。\n"
    "3. 工具代码只能 import 标准库（math/json/re/datetime/os 等），"
    "禁止 subprocess/ctypes/socket/importlib/eval/exec/getattr/__import__；"
    "os 只能用 os.environ / os.getenv，使用 os 前必须先写 import os。"
    "阈值经 os.environ 读取，"
    "代码里的默认值必须与阈值 value 一致。\n"
    "4. 每个工具函数需要 docstring；参数注解只用 str/int/float/bool。\n"
    f"5. 工具不超过 {packs.SPEC_MAX_TOOLS} 个，技能不超过 {packs.SPEC_MAX_SKILLS} 个。\n"
    "6. prompt 必须自包含关键标准（阈值数值、计算公式、审批要求），"
    "不能只写角色；控制在 800 字以内。\n"
    "7. 公式与比较符只使用 ASCII 数学符号：+ - * / %、< <= > >= == !=；"
    "不要使用 ×、÷、−、≤、≥、≠ 等 Unicode 符号。"
    "formulas[].expr 只写数值表达式（变量、常量、四则、比较），"
    "禁止写 True/False 等布尔常量；布尔判断（如是否允许付款）"
    "放到工具代码或阈值 expr 的比较式里。\n"
    "8. 工具内的动态公式统一 `from formula_eval import evaluate`，"
    "调用 `evaluate(表达式, {变量: 数值})`；不要使用 eval/exec，"
    "也不要重复实现公式解析。包会自动携带 formula_eval.py。\n"
    "9. 更新既有包时，现有 spec 的 models 与 env 必须保留，并按新文档调整；"
    "只有文档明确取消某项规则时才删除。无法判断时保留旧规则，不要清空 models。\n"
    "10. 文档中的百分比标准（费率、比例、折扣等）必须写入 models 的 "
    "thresholds（value 可为小数或百分数），不能只写在工具代码里。\n"
    "11. 文档明确写「由各单位自行确定」「另行规定」「不作统一规定」的标准，"
    "必须建一条 missing 阈值并进入 gaps，不能省略。")


# ---------------------------------------------------------------- 草稿仓

def _drafts_dir() -> Path:
    d = Path(config.PACK_DRAFTS_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _draft_path(draft_id: str) -> Path | None:
    if not DRAFT_ID_PATTERN.match(draft_id or ""):
        return None
    return _drafts_dir() / f"{draft_id}.json"


def _load_draft(draft_id: str) -> dict | None:
    p = _draft_path(draft_id)
    if p is None or not p.is_file():
        return None
    try:
        draft = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(draft, dict):
        _ensure_gap_items(draft)
    return draft


def _save_draft(draft: dict) -> None:
    p = _drafts_dir() / f"{draft['draft_id']}.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(draft, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    import os
    os.replace(tmp, p)


def _drop_source_snapshot(draft: dict) -> None:
    """确认/放弃后不再保留源文档全文快照。"""
    src = draft.get("source")
    if isinstance(src, dict):
        src.pop("doc_norm", None)


def _pending_count() -> int:
    n = 0
    for p in _drafts_dir().glob("pkd-*.json"):
        try:
            if json.loads(p.read_text(encoding="utf-8")).get("status") == "pending":
                n += 1
        except (OSError, json.JSONDecodeError):
            continue
    return n


def cleanup_expired_drafts(now: float | None = None) -> int:
    """删除超过 TTL 的 pending 草稿（AC1）；confirmed/discarded 留作审计。"""
    if config.PACK_DRAFT_TTL_DAYS <= 0:
        return 0
    cutoff = (time.time() if now is None else now) \
        - config.PACK_DRAFT_TTL_DAYS * 86400
    removed = 0
    for p in _drafts_dir().glob("pkd-*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if d.get("status") != "pending":
            continue
        try:
            created = float(d.get("created_ts") or 0)
        except (TypeError, ValueError):
            created = 0
        if created and created < cutoff:
            try:
                p.unlink()
                removed += 1
            except OSError:
                continue
    return removed


def list_drafts() -> list[dict]:
    """全部草稿元信息（不含 spec 正文），按创建时间倒序。"""
    cleanup_expired_drafts()
    out = []
    for p in _drafts_dir().glob("pkd-*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(d, dict):
            continue
        _ensure_gap_items(d)
        out.append({k: d.get(k) for k in (
            "draft_id", "name", "description", "status", "created_ts",
            "created_by", "gaps", "gap_items", "update_of", "metrics")})
    out.sort(key=lambda d: d.get("created_ts") or 0, reverse=True)
    return out


# ---------------------------------------------------------------- 生成

def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _normalize_formula(expr: str) -> str:
    """把文档/模型常见的 Unicode 数学符号归一化为 Python 可解析的 ASCII。"""
    return formula_eval.normalize(expr)


def _normalize_spec_math(spec: dict) -> None:
    """归一化 spec 中所有阈值/公式的 expr 与 op，就地修改。"""
    for m in (spec.get("models") or []):
        if not isinstance(m, dict):
            continue
        for t in (m.get("thresholds") or []):
            if not isinstance(t, dict):
                continue
            if t.get("expr"):
                t["expr"] = _normalize_formula(str(t["expr"]))
            if t.get("op"):
                t["op"] = _normalize_formula(str(t["op"]))
        for f in (m.get("formulas") or []):
            if isinstance(f, dict) and f.get("expr"):
                f["expr"] = _normalize_formula(str(f["expr"]))


def _clip(text, n: int = 80) -> str:
    s = str(text or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[:n - 1] + "…"


_GAP_SEVERITY_LABEL = {"blocking": "阻断", "advisory": "提示"}
_GAP_KIND_LABEL = {
    "rules_lost": "规则模型丢失",
    "g3_syntax": "工具代码语法错误",
    "g2_traceability": "溯源未通过",
    "source_quote": "原文依据未命中",
    "deferred_standard": "未量化标准",
    "percent_standard": "百分比标准",
    "missing_threshold": "阈值缺失",
    "other": "其他",
}


def _classify_gap(text: str) -> tuple[str, str, str]:
    """把历史纯文本缺口归类为 (kind, severity, source)。

    v0.58.0 起缺口需要区分阻断/提示两级；旧草稿只有字符串，因此按措辞
    推断。技术性错误（语法、规则模型丢失、溯源失败）阻断落包，业务性
    缺失（阈值/原文/未量化标准）作为提示项，由审批人逐项知悉。
    """
    s = str(text or "")
    if "未保留既有规则模型" in s:
        return "rules_lost", "blocking", "rules"
    if "工具代码语法错误" in s:
        return "g3_syntax", "blocking", "G3"
    if "G2 溯源" in s:
        return "g2_traceability", "blocking", "G2"
    if "source_quote" in s:
        return "source_quote", "advisory", "postprocess"
    if "文档存在未量化标准" in s:
        return "deferred_standard", "advisory", "postprocess"
    if "文档含百分比标准" in s:
        return "percent_standard", "advisory", "postprocess"
    if ("文档未给出" in s or "缺 expr/op" in s
            or "缺少具体数值" in s or "legacy 缺 env" in s):
        return "missing_threshold", "advisory", "postprocess"
    if "布尔常量" in s:
        return "missing_threshold", "advisory", "postprocess"
    return "other", "advisory", ""


def _make_gap_item(text: str) -> dict:
    text = str(text or "").strip()
    kind, severity, source = _classify_gap(text)
    digest = hashlib.sha1(
        f"{kind}|{text}".encode("utf-8")).hexdigest()[:10]
    return {
        "id": f"gap-{digest}",
        "text": text,
        "kind": kind,
        "severity": severity,
        "source": source,
        "label": _GAP_KIND_LABEL.get(kind, "其他"),
    }


def _gap_kind_label(item: dict) -> str:
    """缺口类型的用户可见名称；内部 kind 保持英文，界面只显示中文。"""
    kind = str((item or {}).get("kind") or "")
    return _GAP_KIND_LABEL.get(kind, "其他")


def _gap_items_from_texts(gaps) -> list[dict]:
    """文本缺口 → 去重后的结构化缺口项（保持首次出现顺序）。"""
    items: list[dict] = []
    seen: set[str] = set()
    for raw in (gaps or []):
        if isinstance(raw, dict):
            text = str(raw.get("text") or "").strip()
        else:
            text = str(raw or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        items.append(_make_gap_item(text))
    return items


def _ensure_gap_items(draft: dict, persist: bool = False) -> list[dict]:
    """确保草稿同时带 gaps（字符串）与 gap_items（结构化）。

    旧草稿只在磁盘上有 gaps 字符串，读取时即时补 gap_items，不强制回写；
    生成/编辑/确认时再落盘。返回最新的 gap_items。
    """
    items = _gap_items_from_texts(draft.get("gaps") or [])
    draft["gaps"] = [item["text"] for item in items]
    draft["gap_items"] = items
    if persist:
        _save_draft(draft)
    return items


def _gate_blockers(gates: dict) -> list[str]:
    """门禁 fail 属于阻断项；skipped 只提示，不阻断。"""
    out: list[str] = []
    for key, result in (gates or {}).items():
        if not isinstance(result, dict) or result.get("status") != "fail":
            continue
        issues = "；".join(str(x)[:240] for x in
                           (result.get("issues") or [])[:3])
        out.append(f"{key} 未通过" + (f"：{issues}" if issues else ""))
    return out


def _ack_ids(value) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        raw = re.split(r"[\s,，;；]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = [str(x) for x in value]
    else:
        raw = [str(value)]
    return {x.strip() for x in raw if x.strip()}


def confirmation_state(draft: dict) -> dict:
    """计算确认落包前置条件：阻断项、提示项、未确认项。"""
    items = _ensure_gap_items(draft)
    blocking_gaps = [i for i in items if i["severity"] == "blocking"]
    advisory_gaps = [i for i in items if i["severity"] != "blocking"]
    blockers = _gate_blockers(draft.get("gates") or {})
    blockers.extend(f"阻断级缺口：{i['text']}" for i in blocking_gaps)
    # 门禁问题可能与缺口文本重复，保留首次出现
    blockers = list(dict.fromkeys(blockers))
    ack = draft.get("gap_ack") if isinstance(draft.get("gap_ack"), dict) else {}
    acked = _ack_ids(ack.get("ids"))
    unacked = [i for i in advisory_gaps if i["id"] not in acked]
    return {
        "gap_items": items,
        "blocking_gaps": blocking_gaps,
        "advisory_gaps": advisory_gaps,
        "blockers": blockers,
        "acknowledged_ids": sorted(acked),
        "unacknowledged_gaps": unacked,
        "requires_ack": bool(advisory_gaps),
        "can_confirm": not blockers and not unacked,
    }


def _confirmation_error(state: dict, acknowledged, reason: str) -> str:
    if state["blockers"]:
        return ("确认失败：存在阻断项，不能落包。\n"
                + "\n".join(f"- {x}" for x in state["blockers"][:8]))
    acked = _ack_ids(acknowledged)
    unacked = [i for i in state["advisory_gaps"]
               if i["id"] not in acked]
    if unacked:
        lines = [f"- {i['id']} {i['text']}" for i in unacked[:8]]
        return ("确认失败：还有 "
                f"{len(unacked)} 项提示级缺口未确认，请逐项勾选已知悉。\n"
                + "\n".join(lines))
    if state["advisory_gaps"]:
        text = str(reason or "").strip()
        if len(text) < 2:
            return "确认失败：确认提示级缺口时必须填写理由（至少 2 个字）"
        if len(text) > 500:
            return "确认失败：确认理由不能超过 500 字"
    return ""


def _store_gap_ack(draft: dict, acknowledged, reason: str,
                   username: str) -> None:
    state = confirmation_state(draft)
    if not state["advisory_gaps"]:
        draft.pop("gap_ack", None)
        return
    acked = _ack_ids(acknowledged) & {
        i["id"] for i in state["advisory_gaps"]}
    draft["gap_ack"] = {
        "ids": sorted(acked),
        "reason": str(reason or "").strip(),
        "by": username or "anonymous",
        "ts": time.time(),
    }


def _rule_stats(spec: dict) -> tuple[int, int]:
    """返回 (模型数, 阈值数)，忽略非字典条目。"""
    models = [m for m in (spec.get("models") or []) if isinstance(m, dict)]
    return len(models), sum(len(m.get("thresholds") or []) for m in models)


def _has_legacy_thresholds(spec: dict) -> bool:
    return any(
        isinstance(t, dict) and t.get("status") == "legacy"
        for m in (spec.get("models") or []) if isinstance(m, dict)
        for t in (m.get("thresholds") or []))


def _gate_line(gates: dict) -> str:
    marks = {"pass": "✓", "fail": "✗", "skipped": "-"}
    return "、".join(
        f"{g}({marks.get((r or {}).get('status'), '?')})"
        for g, r in gates.items())


def _unified(label: str, old: str, new: str, limit: int = 50) -> list[str]:
    diff = list(difflib.unified_diff(
        str(old or "").splitlines(), str(new or "").splitlines(),
        fromfile=f"{label}·当前", tofile=f"{label}·新",
        lineterm="", n=2))
    if not diff:
        return []
    if len(diff) > limit:
        diff = diff[:limit] + [f"...（省略 {len(diff) - limit} 行）"]
    return ["```diff", *diff, "```"]


def _threshold_items(spec: dict) -> list[tuple[str, str, str, dict]]:
    """展开 (key, 模型名, 阈值名, 阈值对象)，key 用于稳定比较。"""
    items = []
    for mi, model in enumerate(spec.get("models") or []):
        if not isinstance(model, dict):
            continue
        model_name = str(model.get("id") or f"模型{mi + 1}")
        for ti, threshold in enumerate(model.get("thresholds") or []):
            if not isinstance(threshold, dict):
                continue
            name = str(threshold.get("name") or f"阈值{ti + 1}")
            items.append((f"{model_name}/{name}", model_name, name, threshold))
    return items


def _formula_items(spec: dict) -> list[tuple[str, str, str, dict]]:
    items = []
    for mi, model in enumerate(spec.get("models") or []):
        if not isinstance(model, dict):
            continue
        model_name = str(model.get("id") or f"模型{mi + 1}")
        for fi, formula in enumerate(model.get("formulas") or []):
            if not isinstance(formula, dict):
                continue
            name = str(formula.get("name") or f"公式{fi + 1}")
            items.append((f"{model_name}/{name}", model_name, name, formula))
    return items


def diff_pack_specs(old: dict, new: dict) -> str:
    """既有包与更新 spec 的 Markdown 差异（v0.49.0），总长 ≤20KB。"""
    name = str(new.get("name") or old.get("name") or "")
    lines = [f"### 更新差异「{name}」"]
    changed = False

    for label, key in (("描述", "description"), ("版本", "version")):
        before = str(old.get(key) or "").strip()
        after = str(new.get(key) or "").strip()
        if before != after:
            changed = True
            lines.append(f"- {label}：修改（`{_clip(before)}` → `{_clip(after)}`）")

    old_prompt = str(old.get("prompt") or "")
    new_prompt = str(new.get("prompt") or "")
    if old_prompt.strip() != new_prompt.strip():
        changed = True
        lines.append(f"\n#### 提示词（{len(old_prompt)} → {len(new_prompt)} 字符）")
        lines.extend(_unified("prompt.md", old_prompt, new_prompt, 60))

    old_th = {k: t for k, _, _, t in _threshold_items(old)}
    new_th = {k: t for k, _, _, t in _threshold_items(new)}
    th_added = sorted(set(new_th) - set(old_th))
    th_removed = sorted(set(old_th) - set(new_th))
    th_modified = []
    for key in sorted(set(old_th) & set(new_th)):
        a, b = old_th[key], new_th[key]
        diffs = []
        for field, label in (("expr", "表达式"), ("value", "数值"),
                             ("op", "比较符"),
                             ("status", "状态"), ("env", "环境变量"),
                             ("source_quote", "原文依据")):
            before = str(a.get(field) or "").strip()
            after = str(b.get(field) or "").strip()
            if before != after:
                diffs.append(f"{label} `{_clip(before, 60)}` → "
                             f"`{_clip(after, 60)}`")
        if diffs:
            th_modified.append((key, diffs))
    if th_added or th_removed or th_modified:
        changed = True
        lines.append("\n#### 规则阈值")
        if th_added and not old_th:
            lines.append(f"- 新增 {len(th_added)} 项规则阈值"
                         "（旧包未保存规则模型）")
        else:
            lines.extend(f"- 新增 `{k}`" for k in th_added)
        lines.extend(f"- 删除 `{k}`" for k in th_removed)
        for key, diffs in th_modified:
            lines.append(f"- 修改 `{key}`：" + "；".join(diffs))

    old_fm = {k: f for k, _, _, f in _formula_items(old)}
    new_fm = {k: f for k, _, _, f in _formula_items(new)}
    fm_added = sorted(set(new_fm) - set(old_fm))
    fm_removed = sorted(set(old_fm) - set(new_fm))
    fm_modified = [
        key for key in sorted(set(old_fm) & set(new_fm))
        if str(old_fm[key].get("expr") or "").strip()
        != str(new_fm[key].get("expr") or "").strip()]
    if fm_added or fm_removed or fm_modified:
        changed = True
        lines.append("\n#### 公式")
        if fm_added and not old_fm:
            lines.append(f"- 新增 {len(fm_added)} 项计算公式"
                         "（旧包未保存规则模型）")
        else:
            lines.extend(
                f"- 新增 `{k}`：`{_clip(new_fm[k].get('expr'), 80)}`"
                for k in fm_added)
        lines.extend(f"- 删除 `{k}`" for k in fm_removed)
        lines.extend(
            f"- 修改 `{k}`：`{_clip(old_fm[k].get('expr'), 80)}` → "
            f"`{_clip(new_fm[k].get('expr'), 80)}`" for k in fm_modified)

    old_env = old.get("env") or {}
    new_env = new.get("env") or {}
    added = sorted(set(new_env) - set(old_env))
    removed = sorted(set(old_env) - set(new_env))
    modified = sorted(k for k in set(old_env) & set(new_env)
                      if str(old_env[k]) != str(new_env[k]))
    if added or removed or modified:
        changed = True
        lines.append("\n#### 环境变量")
        lines.extend(f"- 新增 `{k}` = `{_clip(new_env[k], 60)}`" for k in added)
        lines.extend(f"- 删除 `{k}`（原值 `{_clip(old_env[k], 60)}`）"
                     for k in removed)
        lines.extend(
            f"- 修改 `{k}`：`{_clip(old_env[k], 60)}` → "
            f"`{_clip(new_env[k], 60)}`" for k in modified)

    old_tools = {str(t.get("name")): str(t.get("code") or "")
                 for t in (old.get("tools") or []) if isinstance(t, dict)}
    new_tools = {str(t.get("name")): str(t.get("code") or "")
                 for t in (new.get("tools") or []) if isinstance(t, dict)}
    t_added = sorted(set(new_tools) - set(old_tools))
    t_removed = sorted(set(old_tools) - set(new_tools))
    t_modified = sorted(k for k in set(old_tools) & set(new_tools)
                        if old_tools[k].strip() != new_tools[k].strip())
    if t_added or t_removed or t_modified:
        changed = True
        lines.append("\n#### 工具")
        lines.extend(f"- 新增 `{k}`（{len(new_tools[k])} 字符）" for k in t_added)
        lines.extend(f"- 删除 `{k}`" for k in t_removed)
        for k in t_modified:
            lines.append(f"- 修改 `{k}`（{len(old_tools[k])} → "
                         f"{len(new_tools[k])} 字符）")
            lines.extend(_unified(f"tools/{k}.py",
                                  old_tools[k], new_tools[k], 40))

    old_skills = {str(s.get("name")): s
                  for s in (old.get("skills") or []) if isinstance(s, dict)}
    new_skills = {str(s.get("name")): s
                  for s in (new.get("skills") or []) if isinstance(s, dict)}
    s_added = sorted(set(new_skills) - set(old_skills))
    s_removed = sorted(set(old_skills) - set(new_skills))
    s_modified = sorted(
        k for k in set(old_skills) & set(new_skills)
        if str(old_skills[k].get("description") or "")
        != str(new_skills[k].get("description") or "")
        or str(old_skills[k].get("instructions") or "").strip()
        != str(new_skills[k].get("instructions") or "").strip())
    if s_added or s_removed or s_modified:
        changed = True
        lines.append("\n#### 技能")
        lines.extend(
            f"- 新增 `{k}`：{_clip(new_skills[k].get('description'))}"
            for k in s_added)
        lines.extend(f"- 删除 `{k}`" for k in s_removed)
        for k in s_modified:
            lines.append(
                f"- 修改 `{k}`：{_clip(old_skills[k].get('description'))}"
                f" → {_clip(new_skills[k].get('description'))}")
            lines.extend(_unified(f"skills/{k}/SKILL.md",
                                  str(old_skills[k].get("instructions") or ""),
                                  str(new_skills[k].get("instructions") or ""),
                                  40))

    if not changed:
        lines.append("- 未检测到实质差异")
    text = "\n".join(lines)
    if len(text) > 20000:
        text = text[:19900] + "\n\n...（差异过长，已截断）"
    return text


def _threshold_rows(spec: dict) -> list[dict]:
    rows = []
    for m in (spec.get("models") or []):
        if not isinstance(m, dict):
            continue
        for t in (m.get("thresholds") or []):
            if isinstance(t, dict):
                rows.append({"model": m, "threshold": t})
    return rows


def _env_labels(spec: dict) -> dict[str, str]:
    labels = {}
    for row in _threshold_rows(spec):
        t = row["threshold"]
        key = str(t.get("env") or "").strip()
        if key:
            labels[key] = str(t.get("name") or key)
    return labels


def _number(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _change_word(old, new) -> str:
    a, b = _number(old), _number(new)
    if a is None or b is None or a == b:
        return ""
    return "（数值上调）" if b > a else "（数值下调）"


def _describe_spec_changes(old: dict, new: dict) -> tuple[list[str], bool]:
    """把 spec 差异转成审批人可以快速扫读的中文句子。"""
    changes: list[str] = []
    removed_capability = False
    for label, key in (("包描述", "description"), ("版本", "version")):
        before = str(old.get(key) or "").strip()
        after = str(new.get(key) or "").strip()
        if before != after:
            changes.append(f"{label}由「{_clip(before, 60)}」调整为"
                           f"「{_clip(after, 60)}」")

    old_prompt = str(old.get("prompt") or "")
    new_prompt = str(new.get("prompt") or "")
    if old_prompt.strip() != new_prompt.strip():
        changes.append(
            f"角色提示词已更新（{len(old_prompt)} → {len(new_prompt)} 字符）")

    old_env = old.get("env") or {}
    new_env = new.get("env") or {}
    labels = _env_labels(new)
    labels.update(_env_labels(old))
    added = sorted(set(new_env) - set(old_env))
    removed = sorted(set(old_env) - set(new_env))
    modified = sorted(k for k in set(old_env) & set(new_env)
                      if str(old_env[k]) != str(new_env[k]))
    threshold_env_updates = set()
    for key in sorted(set(old_env) & set(new_env)):
        old_t = next((t for _, _, _, t in _threshold_items(old)
                      if t.get("env") == key), None)
        new_t = next((t for _, _, _, t in _threshold_items(new)
                      if t.get("env") == key), None)
        if (old_t is not None and new_t is not None
                and str(old_t.get("value") or "")
                != str(new_t.get("value") or "")):
            threshold_env_updates.add(key)
    for key in added:
        label = labels.get(key, key)
        value = _clip(new_env[key], 60) or "空"
        if label == key:
            changes.append(f"新增规则参数「{key}」，值 {value}")
        else:
            changes.append(f"新增规则参数「{label}」（{key} = {value}）")
    for key in removed:
        removed_capability = True
        label = labels.get(key, key)
        value = _clip(old_env[key], 60) or "空"
        if label == key:
            changes.append(f"移除规则参数「{key}」（原值 {value}）")
        else:
            changes.append(f"移除规则参数「{label}」（{key}，原值 {value}）")
    for key in modified:
        if key in threshold_env_updates:
            continue
        before = _clip(old_env[key], 60) or "空"
        after = _clip(new_env[key], 60) or "空"
        changes.append(
            f"调整「{labels.get(key, key)}」："
            f"{before} → {after}"
            f"{_change_word(old_env[key], new_env[key])}")

    old_th = {k: (m, n, t) for k, m, n, t in _threshold_items(old)}
    new_th = {k: (m, n, t) for k, m, n, t in _threshold_items(new)}
    th_added = sorted(set(new_th) - set(old_th))
    if th_added and not old_th:
        changes.append(f"新增 {len(th_added)} 项规则阈值（旧包未保存规则模型）")
    else:
        for key in th_added:
            model, name, t = new_th[key]
            changes.append(
                f"新增阈值「{name}」（模型 {model}）："
                f"{_clip(t.get('expr'), 60) or '未给表达式'}")
    for key in sorted(set(old_th) - set(new_th)):
        removed_capability = True
        model, name, _ = old_th[key]
        changes.append(f"删除阈值「{name}」（模型 {model}）")
    for key in sorted(set(old_th) & set(new_th)):
        model, name, old_t = old_th[key]
        new_t = new_th[key][2]
        diffs = []
        for field, label in (("expr", "表达式"), ("value", "数值"),
                             ("op", "比较符"),
                             ("status", "状态"), ("env", "环境变量")):
            before = str(old_t.get(field) or "").strip()
            after = str(new_t.get(field) or "").strip()
            if before != after:
                word = _change_word(before, after) \
                    if field == "value" else ""
                diffs.append(f"{label}「{_clip(before, 50)}」→"
                             f"「{_clip(after, 50)}」{word}")
        if diffs:
            changes.append(
                f"调整阈值「{name}」（模型 {model}）：" + "；".join(diffs))

    old_fm = {k: (m, n, f) for k, m, n, f in _formula_items(old)}
    new_fm = {k: (m, n, f) for k, m, n, f in _formula_items(new)}
    fm_added = sorted(set(new_fm) - set(old_fm))
    if fm_added and not old_fm:
        changes.append(f"新增 {len(fm_added)} 项计算公式（旧包未保存规则模型）")
    else:
        for key in fm_added:
            model, name, f = new_fm[key]
            changes.append(f"新增公式「{name}」（模型 {model}）："
                           f"{_clip(f.get('expr'), 60)}")
    for key in sorted(set(old_fm) - set(new_fm)):
        removed_capability = True
        model, name, _ = old_fm[key]
        changes.append(f"删除公式「{name}」（模型 {model}）")
    for key in sorted(set(old_fm) & set(new_fm)):
        model, name, old_f = old_fm[key]
        new_f = new_fm[key][2]
        if str(old_f.get("expr") or "").strip() != \
                str(new_f.get("expr") or "").strip():
            changes.append(
                f"调整公式「{name}」（模型 {model}）："
                f"「{_clip(old_f.get('expr'), 50)}」→"
                f"「{_clip(new_f.get('expr'), 50)}」")

    def by_name(items):
        return {str(x.get("name") or ""): x for x in (items or [])
                if isinstance(x, dict)}

    old_tools, new_tools = by_name(old.get("tools")), by_name(new.get("tools"))
    for name in sorted(set(new_tools) - set(old_tools)):
        changes.append(f"新增工具「{name}」")
    for name in sorted(set(old_tools) - set(new_tools)):
        removed_capability = True
        changes.append(f"删除工具「{name}」")
    for name in sorted(set(old_tools) & set(new_tools)):
        if str(old_tools[name].get("code") or "").strip() != \
                str(new_tools[name].get("code") or "").strip():
            changes.append(f"修改工具「{name}」的实现")

    old_skills = by_name(old.get("skills"))
    new_skills = by_name(new.get("skills"))
    for name in sorted(set(new_skills) - set(old_skills)):
        changes.append(f"新增技能「{name}」")
    for name in sorted(set(old_skills) - set(new_skills)):
        removed_capability = True
        changes.append(f"删除技能「{name}」")
    for name in sorted(set(old_skills) & set(new_skills)):
        a, b = old_skills[name], new_skills[name]
        if (str(a.get("description") or "") != str(b.get("description") or "")
                or str(a.get("instructions") or "").strip()
                != str(b.get("instructions") or "").strip()):
            changes.append(f"修改技能「{name}」的说明或操作指令")
    return changes, removed_capability


def _gate_risk_text(gates: dict) -> str:
    failed = [g for g, r in (gates or {}).items()
              if (r or {}).get("status") == "fail"]
    skipped = [g for g, r in (gates or {}).items()
               if (r or {}).get("status") == "skipped"]
    if failed:
        return f"以下门禁未通过：{'、'.join(failed)}"
    if skipped:
        return f"以下门禁被跳过，需要人工复核：{'、'.join(skipped)}"
    return "五道门均已通过"


def build_approval_summary(spec: dict, gaps: list[str], gates: dict,
                           old: dict | None = None,
                           update_of: str = "") -> str:
    """生成面向审批人的中文摘要（v0.51.0，不调用模型）。"""
    name = str(spec.get("name") or update_of or "未命名")
    description = _clip(spec.get("description"), 120)
    lines: list[str] = []
    removed_capability = False
    if old is not None or update_of:
        changes, removed_capability = (
            _describe_spec_changes(old, spec) if old is not None
            else ([], False))
        lines.append(f"这是一份对领域包「{name}」的更新草稿。")
        if description:
            lines.append(f"更新后的用途说明：{description}")
        if old is None:
            lines.append("目标包当前不可读取，无法生成逐项差异，请先确认目标包状态。")
        elif changes:
            lines.append("主要变化：")
            lines.extend(f"- {x}" for x in changes[:14])
            if len(changes) > 14:
                lines.append(f"- 另有 {len(changes) - 14} 项变化未逐条列出")
        else:
            lines.append("未检测到实质内容变化。")
    else:
        lines.append(f"这是一个新建领域包「{name}」。")
        if description:
            lines.append(f"用途：{description}")
        thresholds = _threshold_rows(spec)
        env = spec.get("env") or {}
        if thresholds:
            lines.append("规则阈值：")
            for row in thresholds[:8]:
                m, t = row["model"], row["threshold"]
                label = str(t.get("name") or "未命名阈值")
                if t.get("status") == "provided" and t.get("env"):
                    value = env.get(str(t.get("env")), "")
                    lines.append(
                        f"- {label}：由 {t.get('env')} 配置，当前值 "
                        f"{_clip(value, 40) or '（空）'}")
                elif t.get("status") == "legacy":
                    value = env.get(str(t.get("env") or ""), "")
                    lines.append(
                        f"- {label}：既有配置项，当前值 "
                        f"{_clip(value, 40) or '（空）'}（迁移未记录判定表达式）")
                elif t.get("status") == "derived":
                    lines.append(
                        f"- {label}：按表达式 {_clip(t.get('expr'), 60)} 计算")
                else:
                    lines.append(f"- {label}：文档未给出，待人工补充")
            if len(thresholds) > 8:
                lines.append(f"- 另有 {len(thresholds) - 8} 项阈值")
        tools = [str(t.get("name")) for t in (spec.get("tools") or [])
                 if isinstance(t, dict)]
        skills = [str(s.get("name")) for s in (spec.get("skills") or [])
                  if isinstance(s, dict)]
        if tools:
            lines.append("提供工具：" + "、".join(f"「{n}」" for n in tools))
        if skills:
            lines.append("提供技能：" + "、".join(f"「{n}」" for n in skills))

    lines.append("门禁与风险：")
    lines.append(f"- {_gate_risk_text(gates)}")
    gap_items = _gap_items_from_texts(gaps)
    blocking_gaps = [g for g in gap_items if g["severity"] == "blocking"]
    advisory_gaps = [g for g in gap_items if g["severity"] != "blocking"]
    if blocking_gaps:
        lines.append(f"- 阻断级缺口 {len(blocking_gaps)} 项，处理前不能落包："
                     + "；".join(_clip(g["text"], 90)
                                for g in blocking_gaps[:5]))
    if advisory_gaps:
        lines.append(f"- 提示级缺口 {len(advisory_gaps)} 项，需审批人逐项知悉："
                     + "；".join(_clip(g["text"], 90)
                                for g in advisory_gaps[:5]))
        if len(advisory_gaps) > 5:
            lines.append(f"- 另有 {len(advisory_gaps) - 5} 项提示级缺口未展开")
    if removed_capability:
        lines.append("- 本变更包含删除规则参数或能力，需确认不会影响现有业务。")

    failed = any((r or {}).get("status") == "fail"
                 for r in (gates or {}).values())
    skipped = any((r or {}).get("status") == "skipped"
                  for r in (gates or {}).values())
    if blocking_gaps:
        decision = "不建议直接批准；阻断级缺口处理前不能落包。"
    elif failed:
        decision = "不建议直接批准；请先处理未通过门禁。"
    elif advisory_gaps:
        decision = "建议先确认缺口处理方式，再决定是否批准。"
    elif removed_capability:
        decision = "建议重点核对被删除或移除的内容后批准。"
    elif skipped:
        decision = "有门禁被跳过，建议人工复核后再批准。"
    else:
        decision = "未发现高风险信号，可按常规流程批准。"
    lines.append(f"审批建议：{decision}")
    return "\n".join(lines)


def _base_spec_for(draft: dict) -> dict | None:
    target = str(draft.get("update_of") or "").strip()
    if not target:
        return None
    try:
        return packs.read_pack_as_spec(target)
    except (ValueError, OSError):
        return None


def _refresh_draft_change(draft: dict, old: dict | None = None) -> None:
    """更新草稿的 diff 与审批摘要；创建草稿只刷新摘要。"""
    spec = draft.get("spec") or {}
    _ensure_gap_items(draft)
    if draft.get("update_of"):
        if old is None:
            old = _base_spec_for(draft)
        if old is not None:
            draft["diff"] = diff_pack_specs(old, spec)
        else:
            draft["diff"] = ""
        summary_old = old
    else:
        summary_old = None
    draft["approval_summary"] = build_approval_summary(
        spec, draft.get("gaps") or [], draft.get("gates") or {},
        old=summary_old, update_of=str(draft.get("update_of") or ""))


def _resolve_doc(doc_path: str,
                 username: str = "") -> tuple[Path | None, str, str]:
    """按字面 → 本人域 → shared 解析文档，只允许本人域或 shared 的上传。"""
    rel = (doc_path or "").strip().lstrip("/\\")
    if not rel:
        return None, "", "doc_path 为空"
    rel_path = Path(rel)
    name = rel_path.name
    candidates = [rel]
    if rel.startswith("uploads/"):
        rest = rel[len("uploads/"):]
        if rest and "/" not in rest.replace("\\", "/"):
            scope = config.user_scope(username) if username else "shared"
            candidates += [f"uploads/{scope}/{rest}", f"uploads/shared/{rest}"]
    elif "/" not in rel.replace("\\", "/"):
        scope = config.user_scope(username) if username else "shared"
        candidates += [f"uploads/{scope}/{name}", f"uploads/shared/{name}"]

    uploads_root = (config.TOOL_WORKSPACE / "uploads").resolve()
    own_scope = (uploads_root / config.user_scope(username)).resolve() \
        if username else None
    shared_scope = (uploads_root / "shared").resolve()
    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        target = (config.TOOL_WORKSPACE / cand).resolve()
        try:
            if not target.is_relative_to(config.TOOL_WORKSPACE):
                continue
            if target.is_relative_to(uploads_root):
                allowed = target.is_relative_to(shared_scope) or (
                    own_scope is not None and target.is_relative_to(own_scope))
                if not allowed:
                    continue
        except (ValueError, OSError):
            continue
        if target.is_file():
            return target, cand, ""
    return None, "", f"文档不存在: {rel}"


def _draft_doc_norm(draft: dict) -> tuple[str, str]:
    """取草稿源文档的规范化文本；新草稿存快照，旧草稿尝试重读源文件。"""
    src = draft.get("source") or {}
    snapshot = str(src.get("doc_norm") or "")
    if snapshot:
        return snapshot, ""
    rel = str(src.get("path") or "").strip()
    if not rel or rel.startswith("（"):
        return "", "草稿缺少源文档快照，G2 无法复检；请重新生成草稿"
    doc_file, _, err = _resolve_doc(rel, str(draft.get("created_by") or ""))
    if doc_file is None:
        return "", f"源文档不可读（{err}），G2 无法复检"
    try:
        raw = doc_file.read_bytes()
    except OSError:
        return "", "源文档不可读，G2 无法复检"
    expected = str(src.get("sha256") or "")
    if expected and hashlib.sha256(raw).hexdigest() != expected:
        return "", "源文档内容已变化，G2 无法复检；请重新生成草稿"
    return _norm_ws(raw.decode("utf-8", errors="replace")), ""


def _strip_json_block(output: str) -> str:
    m = re.search(r"```(?:json)?\s*(.*?)```", output or "", re.S)
    body = m.group(1) if m else (output or "")
    return body.strip()


def _json_candidates(output: str) -> list[str]:
    """收集候选 JSON 文本：所有代码块、全文、首个 { 到末个 }。"""
    text = output or ""
    bodies = [m.group(1) for m in
              re.finditer(r"```(?:json)?\s*(.*?)```", text, re.S)]
    bodies.append(text)
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        bodies.append(text[start:end + 1])
    seen: set[str] = set()
    out: list[str] = []
    for body in bodies:
        body = body.strip()
        if body and body not in seen:
            seen.add(body)
            out.append(body)
    return out


def _parse_spec_output(output: str) -> tuple[dict | None, str]:
    """依次尝试多个候选片段；返回 (spec, 最后错误)。"""
    last_err = "未找到 JSON 对象"
    for body in _json_candidates(output):
        try:
            spec = json.loads(body)
        except (json.JSONDecodeError, ValueError) as e:
            last_err = f"{type(e).__name__}"
            continue
        if isinstance(spec, dict):
            return spec, ""
        last_err = "输出不是 JSON 对象"
    return None, last_err


def _metric_int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _usage_from_response(resp) -> dict:
    """从 LangChain 响应提取 token 与模型名；不同供应商字段不统一。"""
    usage_meta = getattr(resp, "usage_metadata", None)
    usage = usage_meta if isinstance(usage_meta, dict) else {}
    response_meta = getattr(resp, "response_metadata", None)
    response_meta = response_meta if isinstance(response_meta, dict) else {}
    if not usage:
        for key in ("token_usage", "usage"):
            candidate = response_meta.get(key)
            if isinstance(candidate, dict):
                usage = candidate
                break
    input_tokens = _metric_int(
        usage.get("input_tokens", usage.get("prompt_tokens")))
    output_tokens = _metric_int(
        usage.get("output_tokens", usage.get("completion_tokens")))
    total_tokens = _metric_int(usage.get("total_tokens"))
    if not total_tokens:
        total_tokens = input_tokens + output_tokens
    model = str(response_meta.get("model_name")
                or response_meta.get("model") or "")
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "model": model,
    }


_BOOL_CONST_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:True|False|true|false)(?![A-Za-z0-9_])")
_PERCENT_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%")


def _strip_boolean_exprs(spec: dict) -> tuple[list[str], set[int]]:
    """布尔常量不能进公式：清空 expr 并降级 missing，返回 gap 与被降级对象。"""
    gaps: list[str] = []
    stripped: set[int] = set()
    for m in (spec.get("models") or []):
        if not isinstance(m, dict):
            continue
        removed = 0
        for key in ("thresholds", "formulas"):
            for item in (m.get(key) or []):
                if not isinstance(item, dict):
                    continue
                expr = str(item.get("expr") or "")
                if not expr or not _BOOL_CONST_RE.search(expr):
                    continue
                item["expr"] = None
                if key == "thresholds":
                    item["env"] = None
                    item["op"] = None
                item["status"] = "missing"
                stripped.add(id(item))
                removed += 1
        if removed:
            gaps.append(
                f"{m.get('id') or '模型'}: {removed} 条表达式含布尔常量，"
                "已降级 missing（布尔判断应移入工具代码或阈值比较式）")
    return gaps, stripped


def _threshold_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def _num_close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-9, abs(b) * 1e-6)


def _sentence_quote(text: str, start: int, end: int) -> str:
    """取百分比所在整句（。；分隔），保证 source_quote 逐字摘自文档。"""
    left = 0
    right = len(text)
    for mark in ("。", "；", ";"):
        idx = text.rfind(mark, 0, start)
        if idx >= 0:
            left = max(left, idx + 1)
        idx = text.find(mark, end)
        if idx >= 0:
            right = min(right, idx)
    return text[left:right].strip(" \t\r\n:：")


def _threshold_covered(models: list[dict], pct: float, token: str) -> bool:
    frac = pct / 100.0
    for m in models:
        for t in (m.get("thresholds") or []):
            if not isinstance(t, dict):
                continue
            number = _threshold_number(t.get("value"))
            if number is None:
                continue
            quote = _norm_ws(str(t.get("source_quote") or ""))
            if token in quote and (_num_close(number, pct)
                                   or _num_close(number, frac)):
                return True
    return False


def _pct_env_key(token: str, used: set[str]) -> str:
    base = "PCT_" + re.sub(r"[^0-9A-Za-z]+", "_", token).strip("_").upper()
    key = base
    suffix = 2
    while key in used:
        key = f"{base}_{suffix}"
        suffix += 1
    return key


def _backfill_percent_thresholds(spec: dict, doc_norm: str,
                                 provided_envs: dict[str, str],
                                 base_env: dict, spec_env: dict) -> list[str]:
    """文档中的百分比标准若只出现在工具代码里，回灌到 models.thresholds。"""
    gaps: list[str] = []
    models = [m for m in (spec.get("models") or []) if isinstance(m, dict)]
    if not doc_norm:
        return gaps
    if not models:
        if _PERCENT_RE.search(doc_norm):
            gaps.append("文档含百分比标准，但草稿没有规则模型可承载")
        return gaps
    seen: set[str] = set()
    for match in _PERCENT_RE.finditer(doc_norm):
        token = f"{match.group(1)}%"
        if token in seen:
            continue
        seen.add(token)
        pct = float(match.group(1))
        if _threshold_covered(models, pct, token):
            continue
        quote = _sentence_quote(doc_norm, match.start(), match.end())
        if not quote:
            quote = token
        frac = pct / 100.0
        number = packs._threshold_number(frac)
        target = None
        for m in models:
            blob = " ".join(
                str(f.get("expr") or "") for f in (m.get("formulas") or [])
                if isinstance(f, dict))
            if token in blob or (number and str(number) in blob):
                target = m
                break
        target = target or models[0]
        used = set(provided_envs) | set(base_env) | set(spec_env)
        env_key = _pct_env_key(token, used)
        provided_envs[env_key] = str(number)
        target.setdefault("thresholds", []).append({
            "name": f"费率标准{token}",
            "env": env_key,
            "value": number,
            "expr": number,
            "op": "==",
            "status": "provided",
            "source_quote": quote,
        })
    return gaps


def _ensure_import(code: str, module: str) -> str:
    """代码使用 module.* 但未导入时补一行 import；只用于标准库白名单。"""
    if not code.strip():
        return code
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    imported: set[str] = set()
    used = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
        elif (isinstance(node, ast.Attribute)
              and isinstance(node.value, ast.Name)
              and node.value.id == module):
            used = True
    if not used or module in imported:
        return code
    insert_at = 0
    for node in tree.body:
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            insert_at = node.end_lineno or insert_at
        elif isinstance(node, ast.ImportFrom) and node.module == "__future__":
            insert_at = node.end_lineno or insert_at
        else:
            break
    lines = code.split("\n")
    lines.insert(insert_at, f"import {module}")
    return "\n".join(lines)


def _ensure_tool_imports(spec: dict) -> None:
    for tool in (spec.get("tools") or []):
        if isinstance(tool, dict):
            tool["code"] = _ensure_import(str(tool.get("code") or ""), "os")


_DEFERRED_STANDARD_RE = re.compile(
    r"自行(?:确定|制定|规定)|不作统一规定|另行(?:规定|确定|制定)"
    r"|由[^。；;！？!?\n]{0,24}(?:确定|制定|规定)")


def _tool_syntax_issues(spec: dict) -> list[str]:
    """只收集 SyntaxError，供 G3 语法修复回灌；导入白名单问题不在此列。"""
    issues = []
    for tool in (spec.get("tools") or []):
        if not isinstance(tool, dict):
            continue
        code = str(tool.get("code") or "")
        try:
            ast.parse(code)
        except SyntaxError as e:
            issues.append(
                f"{tool.get('name')}: SyntaxError: {e.msg}"
                f" (line {e.lineno})")
    return issues


def _deferred_standard_gaps(spec: dict, doc_norm: str) -> list[str]:
    """文档声明「自行确定/另行规定」的标准，若草稿未建阈值则补 gap。"""
    gaps: list[str] = []
    if not doc_norm:
        return gaps
    quotes = []
    for model in (spec.get("models") or []):
        if not isinstance(model, dict):
            continue
        for threshold in (model.get("thresholds") or []):
            if not isinstance(threshold, dict):
                continue
            if threshold.get("status") not in ("missing", "legacy"):
                continue
            quote = _norm_ws(str(threshold.get("source_quote") or ""))
            if quote:
                quotes.append(quote)
    for sentence in re.split(r"(?<=[。；;！？!?])", doc_norm):
        if not sentence or not _DEFERRED_STANDARD_RE.search(sentence):
            continue
        if any(q in sentence or sentence in q for q in quotes):
            continue
        gaps.append(
            "文档存在未量化标准（需人工补充）：" + sentence[:160])
    return gaps


def _postprocess_spec(spec: dict, doc_norm: str,
                      base_spec: dict | None = None,
                      backfill_percent: bool = True) -> tuple[dict, list[str]]:
    """阈值三态硬规则后处理（spec §2.4）。返回 (spec, gaps)。"""
    gaps: list[str] = []
    provided_envs: dict[str, str] = {}
    legacy_envs: dict[str, str] = {}
    base_env = (base_spec or {}).get("env") or {}
    spec_env = spec.get("env") if isinstance(spec.get("env"), dict) else {}
    models = spec.get("models") or []
    if isinstance(models, dict):
        models = [models]
        spec["models"] = models
    _normalize_spec_math(spec)
    bool_gaps, bool_stripped = _strip_boolean_exprs(spec)
    gaps.extend(bool_gaps)
    models = spec.get("models") or []
    for m in models:
        if not isinstance(m, dict):
            continue
        for t in (m.get("thresholds") or []):
            if not isinstance(t, dict):
                continue
            status = t.get("status")
            if status == "legacy":
                key = str(t.get("env") or "").strip()
                raw = spec_env.get(key)
                if raw is None or not str(raw).strip():
                    raw = base_env.get(key)
                number = packs._threshold_number(
                    t.get("value")) or packs._threshold_number(raw)
                if not key or (key not in spec_env and key not in base_env):
                    t["status"] = "missing"
                    t["env"] = None
                    gaps.append(f"{m.get('id')}.{t.get('name')}: "
                                "legacy 缺 env，降级为 missing")
                else:
                    t["expr"] = None
                    t["op"] = None
                    if number is not None:
                        t["value"] = number
                    legacy_envs[key] = str(raw or number or "")
            elif status == "provided":
                env_key = str(t.get("env") or "").strip()
                quote = str(t.get("source_quote") or "")
                if not t.get("expr") or not t.get("op"):
                    t["status"] = "missing"
                    t["env"] = None
                    gaps.append(f"{m.get('id')}.{t.get('name')}: "
                                "provided 缺 expr/op，降级为 missing")
                elif _norm_ws(quote) not in doc_norm:
                    t["status"] = "missing"
                    t["env"] = None
                    gaps.append(f"{m.get('id')}.{t.get('name')}: "
                                "source_quote 未在文档中命中，降级为 missing")
                elif not env_key:
                    # 常量比较阈值误标 provided：按 derived 处理，不产生噪声 gap
                    t["status"] = "derived"
                    t["env"] = None
                    number = packs._infer_threshold_value(t)
                    if number is not None:
                        t["value"] = number
                else:
                    number = packs._infer_threshold_value(t)
                    if number is None:
                        t["status"] = "missing"
                        t["env"] = None
                        gaps.append(f"{m.get('id')}.{t.get('name')}: "
                                    "provided 缺少具体数值，降级为 missing")
                    else:
                        t["value"] = number
                        t["env"] = env_key
                        provided_envs[env_key] = str(number)
            else:
                # derived/missing：不得携带 env（模型幻觉直接丢弃）
                t["env"] = None
                if status not in ("derived", "missing"):
                    t["status"] = "missing"
                if t["status"] == "missing" and id(t) not in bool_stripped:
                    gaps.append(f"{m.get('id')}.{t.get('name')}: 文档未给出阈值")
        for f in (m.get("formulas") or []):
            if (isinstance(f, dict) and f.get("status") == "missing"
                    and id(f) not in bool_stripped):
                gaps.append(f"{m.get('id')}.公式 {f.get('name')}: 文档未给出")
    # 阈值数值推断完成后再回灌，避免把已给出的百分比重复补一遍
    if backfill_percent:
        gaps.extend(_backfill_percent_thresholds(
            spec, doc_norm, provided_envs, base_env, spec_env))
    gaps.extend(_deferred_standard_gaps(spec, doc_norm))
    # spec.env 键集合 = provided 阈值 env 集合，值为文档给出的实际数值
    spec["env"] = {**legacy_envs, **provided_envs}
    return spec, gaps


async def _invoke_llm(messages: list, metrics: dict | None = None) -> str:
    llm = STATE.llm
    if llm is None:
        raise RuntimeError("mock")
    started = time.perf_counter()
    resp = await llm.ainvoke(messages, config={"tags": ["pack_draft"]})
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    content = getattr(resp, "content", resp)
    if metrics is not None:
        usage_info = _usage_from_response(resp)
        metrics["calls"] += 1
        metrics["llm_ms"] += elapsed_ms
        metrics["input_tokens"] += usage_info["input_tokens"]
        metrics["output_tokens"] += usage_info["output_tokens"]
        metrics["total_tokens"] += usage_info["total_tokens"]
        if usage_info["model"]:
            metrics["model"] = usage_info["model"]
        metrics["attempts"].append({
            "elapsed_ms": elapsed_ms,
            "input_tokens": usage_info["input_tokens"],
            "output_tokens": usage_info["output_tokens"],
            "total_tokens": usage_info["total_tokens"],
        })
    return content if isinstance(content, str) else str(content or "")


async def draft_pack_from_doc(doc_path: str = "", doc_text: str = "",
                              requirements: str = "",
                              target_pack: str = "") -> str:
    """从文档生成领域包草稿：生成 → 五道门 → 落草稿仓。失败不落任何文件。

    target_pack 非空时生成既有包的更新草稿：读取当前包内容注入提示词，
    包名锁定目标，落草稿时附 diff（v0.49.0）。
    """
    identity = usage.current_identity.get()
    username = getattr(identity, "username", "") or "anonymous"
    role = getattr(identity, "role", "") or ""
    if STATE.llm is None:
        return ("生成失败：文档转包需要真实模型支持"
                "（当前为 Mock 模式，不产生草稿）")
    gen_started = time.perf_counter()
    metrics = {
        "model": str(getattr(STATE.llm, "model_name", "")
                     or getattr(STATE.llm, "model", "") or ""),
        "calls": 0,
        "llm_ms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "attempts": [],
    }

    target = str(target_pack or "").strip().lower()
    base_spec = None
    base_json = ""
    legacy_target = False
    if target:
        try:
            base_spec = packs.read_pack_as_spec(target)
        except ValueError as e:
            return f"生成失败：{e}"
        legacy_target = packs.is_legacy_pack(target)
        base_json = json.dumps(base_spec, ensure_ascii=False, indent=2)
        if len(base_json) > 200_000:
            return ("生成失败：既有包内容超过 20 万字符，无法注入生成上下文；"
                    "请先精简该包")

    text = ""
    rel = ""
    raw_bytes = b""
    if (doc_path or "").strip():
        doc_file, rel, err = _resolve_doc(doc_path, username)
        if doc_file is None:
            return f"生成失败：{err}"
        try:
            raw_bytes = doc_file.read_bytes()
            text = raw_bytes.decode("utf-8", errors="replace")
        except OSError:
            return "生成失败：文档不存在或不可读"
    elif (doc_text or "").strip():
        text = doc_text
        raw_bytes = text.encode("utf-8")
        rel = "（对话粘贴）"
    else:
        return "生成失败：请提供 doc_path（uploads/ 下的文档）或 doc_text（直接粘贴）"
    if not text.strip():
        return "生成失败：文档内容为空"
    if len(text) > config.PACK_DRAFT_MAX_DOC_CHARS:
        return (f"生成失败：文档超过 {config.PACK_DRAFT_MAX_DOC_CHARS} 字符上限"
                "（不静默截断），请拆分或精简后重试")
    cleanup_expired_drafts()
    if _pending_count() >= config.PACK_DRAFT_MAX_PENDING:
        return (f"生成失败：待确认草稿已达上限（{config.PACK_DRAFT_MAX_PENDING} 份），"
                "请先确认或丢弃部分草稿")

    from . import tools_builtin  # 延迟导入避免循环
    doc_redacted = tools_builtin._redact_secrets(text)

    from langchain_core.messages import HumanMessage, SystemMessage
    human = f"文档如下：\n\n{doc_redacted}"
    if requirements.strip():
        human += f"\n\n补充要求：{requirements.strip()}"
    if base_spec is not None:
        human += (
            f"\n\n这是对既有领域包「{target}」的更新。包名必须保持 "
            f"{target}。请先对照下面的现有内容，再输出完整的新 spec"
            "（不是补丁）；未要求改动的部分保持原样，不要无故删除现有"
            "规则模型（models）、工具、技能或环境变量。新文档调整阈值时，"
            "请在新 models 中保留对应阈值并更新 expr/env/source_quote，"
            "不要只改工具代码。\n\n现有包 spec：\n```json\n"
            f"{base_json}\n```")
    messages = [SystemMessage(content=_GEN_SYSTEM), HumanMessage(content=human)]

    spec = None
    gaps: list[str] = []
    gates: dict = {}
    spec_bytes = b""
    doc_norm = _norm_ws(text)
    last_err = ""
    old_model_count, old_threshold_count = _rule_stats(base_spec or {})
    max_attempts = 3
    gate_retried = False
    g2_retried = False
    for attempt in range(max_attempts):
        try:
            output = await _invoke_llm(messages, metrics)
        except Exception as e:
            return f"生成失败：模型调用异常（{type(e).__name__}）"
        parsed, parse_err = _parse_spec_output(output)
        if parsed is None:
            last_err = parse_err
            if attempt < max_attempts - 1:
                messages.append(HumanMessage(content=(
                    "上一次输出不是合法 JSON，请只输出修正后的一个 ```json 代码块。\n"
                    "上一次输出（截断）：\n" + (output or "")[:4000])))
                continue
            return f"生成失败：模型输出解析失败（{last_err}），未落任何草稿"
        spec = parsed

        if target:
            name = target
        else:
            name = re.sub(r"[^a-z0-9-]+", "-",
                          str(spec.get("name") or "").strip().lower()).strip("-")
            if not packs.NAME_PATTERN.match(name or ""):
                name = ("pack-" + hashlib.sha256(
                    text.encode("utf-8")).hexdigest()[:8])
            if (packs._packs_dir() / name).exists():
                return f"生成失败：领域包「{name}」已存在，请先删除或改名"
        spec["name"] = name

        _ensure_tool_imports(spec)
        spec, gaps = _postprocess_spec(spec, doc_norm, base_spec)
        if base_spec is not None:
            old_version = str(base_spec.get("version") or "").strip()
            if old_version and not str(spec.get("version") or "").strip():
                spec["version"] = old_version
            # 更新草稿只要求模型给出 env 键；既有包的默认值不因生成器重置而丢失
            old_env = base_spec.get("env") or {}
            new_env = spec.get("env") or {}
            for k in list(new_env):
                if not str(new_env[k] or "") and str(old_env.get(k) or ""):
                    new_env[k] = str(old_env[k])
        new_model_count, new_threshold_count = _rule_stats(spec)
        lost_rules = bool(
            base_spec is not None and old_model_count
            and ((not new_model_count)
                 or (old_threshold_count and not new_threshold_count)))
        spec_bytes = json.dumps(spec, ensure_ascii=False).encode("utf-8")
        if len(spec_bytes) > config.PACK_DRAFT_MAX_TOTAL_BYTES:
            return (f"生成失败：草稿超过 "
                    f"{config.PACK_DRAFT_MAX_TOTAL_BYTES // 1024}KB "
                    "上限，请精简文档")

        gates = run_gates(spec, doc_norm, legacy=legacy_target)
        g4 = gates.get("G4") or {}
        g4_failed = g4.get("status") == "fail"
        g3_syntax = _tool_syntax_issues(spec)
        g2 = gates.get("G2") or {}
        g2_failed = g2.get("status") == "fail"
        parts = []
        retry = False
        if not gate_retried and (g4_failed or g3_syntax or lost_rules):
            gate_retried = True
            retry = True
            if g3_syntax:
                parts.append(
                    "上一次生成的工具代码存在 Python 语法错误（G3），"
                    "请修正后重新输出完整 JSON。\n失败详情：\n"
                    + "\n".join(str(x)[:400] for x in g3_syntax[:5]))
            if g4_failed:
                issues = "\n".join(
                    str(x)[:800] for x in (g4.get("issues") or [])[:5])
                parts.append(
                    "上一次生成的工具在沙箱空参调用失败（G4），请修正后重新输出完整 "
                    "JSON。\n常见原因：必填参数没有默认值、导入被禁模块、函数签名"
                    "不可空参调用、返回值不是可序列化对象。\n失败详情：\n"
                    + (issues or "（无详情）"))
            if lost_rules:
                old_models_json = json.dumps(
                    base_spec.get("models") or [], ensure_ascii=False, indent=1)
                parts.append(
                    "上一次输出丢失了既有规则模型：旧包有 "
                    f"{old_model_count} 个模型 / {old_threshold_count} 个阈值，"
                    f"新稿只有 {new_model_count} 个模型 / "
                    f"{new_threshold_count} 个阈值。除非文档明确要求删除，"
                    "必须在 models 中保留这些阈值，并按新文档更新 expr、env 和 "
                    "source_quote；不要只改工具代码。\n旧 models：\n```json\n"
                    + old_models_json[:6000] + "\n```")
        if not g2_retried and g2_failed:
            g2_retried = True
            retry = True
            issues = "\n".join(
                str(x)[:400] for x in (g2.get("issues") or [])[:5])
            parts.append(
                "上一次生成的草稿未通过 G2 溯源（source_quote 未在文档中逐字"
                "命中）。请重新输出完整 JSON：source_quote 必须逐字摘自文档；"
                "无法逐字引用时把该项标为 missing，不要编造引用。\n"
                "失败详情：\n" + (issues or "（无详情）"))
        if retry and attempt < max_attempts - 1:
            messages.append(HumanMessage(content=(
                "上一次输出需要修正，请重新输出完整 JSON。\n\n"
                + "\n\n".join(parts))))
            spec = None
            continue
        if lost_rules:
            gaps.append(
                "更新稿未保留既有规则模型（旧包 "
                f"{old_model_count} 个模型 / {old_threshold_count} 个阈值），"
                "落包会被阻止；请补齐 models 或放弃")
        if g2_failed:
            issues = "；".join(
                str(x)[:200] for x in (g2.get("issues") or [])[:3])
            gaps.append(
                "G2 溯源回灌后仍未通过（source_quote 未逐字命中）："
                + (issues or "未返回详情"))
        if g3_syntax:
            gaps.append(
                "工具代码语法错误在回灌后仍未修复（G3）："
                + "；".join(g3_syntax[:3]))
        break
    if spec is None:
        return f"生成失败：模型输出解析失败（{last_err}），未落任何草稿"

    draft_id = "pkd-" + hashlib.sha256(
        f"{name}|{spec_bytes.decode('utf-8', 'replace')}|{time.time()}".encode(
            "utf-8")).hexdigest()[:16]
    metrics["elapsed_ms"] = int((time.perf_counter() - gen_started) * 1000)
    draft = {
        "draft_id": draft_id,
        "name": name,
        "description": str(spec.get("description") or ""),
        "status": "pending",
        "created_ts": time.time(),
        "created_by": username,
        "created_role": role,
        "source": {
            "path": rel,
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "chars": len(text),
            "quote": _norm_ws(text)[:200],
            "doc_norm": doc_norm,
        },
        "spec": spec,
        "gaps": gaps,
        "gates": gates,
        "metrics": metrics,
    }
    if target:
        draft["update_of"] = target
        draft["legacy_target"] = legacy_target
    _refresh_draft_change(draft, base_spec)
    try:
        _save_draft(draft)
    except OSError:
        return "生成失败：草稿写入失败"
    audit.log(username, role, "生成包草稿", draft_id,
              f"name={name} source={rel} chars={len(text)} "
              f"calls={metrics['calls']} elapsed_ms={metrics['elapsed_ms']} "
              f"tokens={metrics['total_tokens']}")
    failed = [g for g, r in gates.items() if r.get("status") == "fail"]
    gate_line = _gate_line(gates)
    msg = (f"已生成包草稿「{name}」{'（更新既有包）' if target else ''}"
           f"（draft_id: {draft_id}）\n"
           f"五道门：{gate_line}\n"
           f"工具 {len(spec.get('tools') or [])} 个 / 技能 "
           f"{len(spec.get('skills') or [])} 个 / 阈值键 {len(spec.get('env') or {})} 个")
    if gaps:
        msg += f"\ngaps（{len(gaps)}）：" + "；".join(gaps[:5])
    if metrics["calls"]:
        msg += (f"\n生成指标：模型调用 {metrics['calls']} 次 / "
                f"耗时 {metrics['elapsed_ms'] / 1000:.1f}s / "
                f"tokens {metrics['total_tokens']}")
    if failed:
        msg += (f"\n⚠️ 未通过的门：{'、'.join(failed)}"
                "（属于阻断项，处理前不能确认落包）")
    blocking = sum(1 for x in _gap_items_from_texts(gaps)
                   if x["severity"] == "blocking")
    if blocking:
        msg += f"\n⚠️ 阻断级缺口 {blocking} 项，处理前不能确认落包。"
    if target:
        msg += "\n更新差异已写入草稿，preview_pack_draft 可查看。"
    msg += "\n用 preview_pack_draft 查看完整预览，confirm_pack_draft 审批落包。"
    return msg


# ---------------------------------------------------------------- 五道门

def gate_structure(spec: dict, legacy: bool = False) -> dict:
    """G1 结构：包名/计数/体积/env 键合法性。"""
    issues = []
    name = str(spec.get("name") or "")
    if not packs.NAME_PATTERN.match(name):
        issues.append(f"包名 {name!r} 非法")
    if not str(spec.get("description") or "").strip():
        issues.append("description 为空")
    tools = spec.get("tools") or []
    skills_ = spec.get("skills") or []
    env = spec.get("env") or {}
    if not legacy:
        if len(tools) > packs.SPEC_MAX_TOOLS:
            issues.append(f"工具数 {len(tools)} > {packs.SPEC_MAX_TOOLS}")
        if len(skills_) > packs.SPEC_MAX_SKILLS:
            issues.append(f"技能数 {len(skills_)} > {packs.SPEC_MAX_SKILLS}")
        if len(env) > packs.SPEC_MAX_ENV_KEYS:
            issues.append(f"env 键数 {len(env)} > {packs.SPEC_MAX_ENV_KEYS}")
    for k in env:
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(k)):
            issues.append(f"env 变量名非法: {k}")
    for t in tools:
        code = str(t.get("code") or "")
        limit = (custom_tools.LEGACY_MAX_CODE_BYTES if legacy
                 else custom_tools.MAX_CODE_BYTES)
        if len(code.encode("utf-8")) > limit:
            issues.append(f"工具 {t.get('name')} 超过 {limit // 1000}KB")
    total = len(json.dumps(spec, ensure_ascii=False).encode("utf-8"))
    if total > config.PACK_DRAFT_MAX_TOTAL_BYTES:
        issues.append(f"草稿 {total}B 超过 {config.PACK_DRAFT_MAX_TOTAL_BYTES}B")
    return {"status": "pass" if not issues else "fail", "issues": issues}


def gate_traceability(spec: dict, doc_norm: str) -> dict:
    """G2 溯源：provided/derived 的 source_quote 必须在文档中真实命中。"""
    issues = []
    for m in (spec.get("models") or []):
        if not isinstance(m, dict):
            continue
        for t in (m.get("thresholds") or []):
            if not isinstance(t, dict):
                continue
            if t.get("status") in ("provided", "derived"):
                quote = _norm_ws(str(t.get("source_quote") or ""))
                if not quote or quote not in doc_norm:
                    issues.append(f"{m.get('id')}.{t.get('name')}: source_quote 未命中")
        for f in (m.get("formulas") or []):
            if isinstance(f, dict) and f.get("status") == "derived":
                quote = _norm_ws(str(f.get("source_quote") or ""))
                if not quote or quote not in doc_norm:
                    issues.append(f"{m.get('id')}.公式 {f.get('name')}: 未命中")
    return {"status": "pass" if not issues else "fail", "issues": issues}


def gate_code(spec: dict, legacy: bool = False) -> dict:
    """G3 代码：import 白名单 strict。"""
    issues = []
    for t in (spec.get("tools") or []):
        errs = custom_tools.check_tool_imports(str(t.get("code") or ""),
                                               strict=not legacy)
        issues.extend(f"{t.get('name')}: {e}" for e in errs)
    return {"status": "pass" if not issues else "fail", "issues": issues}


def gate_sandbox(spec: dict) -> dict:
    """G4 沙箱直跑：/run_tool 直传 code。沙箱不可达时 skipped。"""
    if not custom_tools._sandbox_up():
        return {"status": "skipped", "issues": ["沙箱不可达，未执行"],
                "results": {}}
    issues = []
    results = {}
    env = spec.get("env") or {}
    env_sample = {str(k): str(v) for k, v in env.items()
                  if str(v or "").strip()}
    if not env_sample:
        env_sample = {str(k): "100" for k in env}
    for t in (spec.get("tools") or []):
        name = str(t.get("name") or "")
        r = custom_tools._sandbox_run_tool(name, {}, "", env_sample,
                                           str(t.get("code") or ""))
        results[name] = r[:200]
        if r.startswith("沙箱"):
            issues.append(f"{name}: {r[:120]}")
    return {"status": "pass" if not issues else "fail",
            "issues": issues, "results": results}


def _eval_formula(expr: str):
    """G5 数值冒烟：未提供的变量一律按 1.0 代入，复用共享求值器。"""
    return formula_eval.evaluate(expr, name_default=1.0)


def gate_formula(spec: dict) -> dict:
    """G5 公式复算：受限求值器数值代入跑通。"""
    issues = []
    for m in (spec.get("models") or []):
        if not isinstance(m, dict):
            continue
        for t in (m.get("thresholds") or []):
            if isinstance(t, dict) and t.get("expr"):
                try:
                    _eval_formula(str(t["expr"]))
                except (ValueError, SyntaxError, ZeroDivisionError,
                        TypeError, OverflowError) as e:
                    issues.append(f"{m.get('id')}.{t.get('name')}: {e}")
        for f in (m.get("formulas") or []):
            if isinstance(f, dict) and f.get("expr"):
                try:
                    _eval_formula(str(f["expr"]))
                except (ValueError, SyntaxError, ZeroDivisionError,
                        TypeError, OverflowError) as e:
                    issues.append(f"{m.get('id')}.公式 {f.get('name')}: {e}")
    return {"status": "pass" if not issues else "fail", "issues": issues}


def run_gates(spec: dict, doc_norm: str, legacy: bool = False) -> dict:
    return {
        "G1": gate_structure(spec, legacy),
        "G2": gate_traceability(spec, doc_norm),
        "G3": gate_code(spec, legacy),
        "G4": ({"status": "skipped",
                "issues": ["既有包工具需要业务输入，未做空参冒烟"]}
               if legacy else gate_sandbox(spec)),
        "G5": gate_formula(spec),
    }


# ---------------------------------------------------------------- 预览 / 确认 / 放弃

def preview_text(draft: dict) -> str:
    spec = draft.get("spec") or {}
    gates = draft.get("gates") or {}
    lines = [f"## 包草稿预览「{draft.get('name')}」",
             f"- draft_id: {draft.get('draft_id')}",
             f"- 描述: {draft.get('description')}",
             f"- 来源: {draft.get('source', {}).get('path')} "
             f"（{draft.get('source', {}).get('chars')} 字符，"
             f"sha256 {str(draft.get('source', {}).get('sha256'))[:16]}…）",
             f"- 状态: {draft.get('status')}"]
    metrics = draft.get("metrics") or {}
    if metrics.get("calls"):
        lines.append(
            f"- 生成指标: 模型调用 {metrics.get('calls')} 次 / "
            f"耗时 {_metric_int(metrics.get('elapsed_ms')) / 1000:.1f}s / "
            f"LLM {_metric_int(metrics.get('llm_ms')) / 1000:.1f}s / "
            f"tokens {_metric_int(metrics.get('total_tokens'))}"
            f"（入 {_metric_int(metrics.get('input_tokens'))} / "
            f"出 {_metric_int(metrics.get('output_tokens'))}）")
    if draft.get("update_of"):
        lines.append(f"- 更新目标: packs/{draft.get('update_of')}")
    summary = str(draft.get("approval_summary") or "").strip()
    if not summary:
        summary = build_approval_summary(
            spec, draft.get("gaps") or [], gates,
            old=_base_spec_for(draft) if draft.get("update_of") else None,
            update_of=str(draft.get("update_of") or ""))
    if summary:
        lines.append("\n### 审批摘要\n" + summary)
    models = spec.get("models") or []
    env = spec.get("env") or {}
    lines.append(f"- 模型 {len(models)} / 阈值键 {len(env)} / "
                 f"工具 {len(spec.get('tools') or [])} / "
                 f"技能 {len(spec.get('skills') or [])}")
    lines.append("\n### 阈值表")
    lines.append("| 模型 | 参数 | 数值 | 环境变量 | 表达式 | 状态 |")
    lines.append("|---|---|---|---|---|---|")
    status_label = {"provided": "已提供", "derived": "推导",
                    "missing": "缺失", "legacy": "既有"}
    for m in models:
        if not isinstance(m, dict):
            continue
        for t in (m.get("thresholds") or []):
            if isinstance(t, dict):
                lines.append(
                    f"| {m.get('id')} | {t.get('name')} | "
                    f"{t.get('value') or '—'} | {t.get('env') or '—'} "
                    f"| `{str(t.get('expr') or '')[:40]}` | "
                    f"{status_label.get(t.get('status'), t.get('status'))} |")
    tools = spec.get("tools") or []
    if tools:
        lines.append("\n### 工具")
        for t in tools:
            code = str(t.get("code") or "")
            lines.append(f"- `{t.get('name')}`（{len(code)} 字符）")
    skills_ = spec.get("skills") or []
    if skills_:
        lines.append("\n### 技能")
        for s in skills_:
            lines.append(f"- `{s.get('name')}`：{s.get('description')}")
    prompt = str(spec.get("prompt") or "").strip()
    if prompt:
        lines.append(f"\n### 提示词摘要\n{prompt[:300]}")
    if draft.get("diff"):
        lines.append("\n" + str(draft.get("diff")))
    gap_items = _gap_items_from_texts(draft.get("gaps") or [])
    if gap_items:
        lines.append("\n### 缺口（阻断项必须先处理，提示项需审批人知悉）")
        for item in gap_items:
            lines.append(
                f"- [{_GAP_SEVERITY_LABEL.get(item['severity'], item['severity'])}"
                f" · {_gap_kind_label(item)}] {item['id']} {item['text']}")
    state = confirmation_state(draft)
    lines.append("\n### 确认条件")
    if state["blockers"]:
        lines.append("- 当前不可落包：")
        lines.extend(f"  - {x}" for x in state["blockers"][:8])
    elif state["unacknowledged_gaps"]:
        lines.append(
            f"- 还有 {len(state['unacknowledged_gaps'])} 项提示级缺口未确认；"
            "确认时需逐项知悉并填写理由。")
    elif state["advisory_gaps"]:
        lines.append("- 提示级缺口均已确认，可进入审批。")
    else:
        lines.append("- 无缺口，可直接进入审批。")
    lines.append("\n### 五道门")
    status_label = {"pass": "通过", "fail": "未通过",
                    "skipped": "跳过"}
    for g, r in gates.items():
        mark = {"pass": "✓", "fail": "✗", "skipped": "−"}.get(
            r.get("status"), "?")
        lines.append(f"- {g} {mark} "
                     f"{status_label.get(r.get('status'), r.get('status'))}"
                     + (f"：{'；'.join(r.get('issues') or [])[:200]}"
                        if r.get("issues") else ""))
    return "\n".join(lines)


def preview_pack_draft(draft_id: str) -> str:
    draft = _load_draft(draft_id)
    if draft is None:
        return f"草稿 {draft_id} 不存在"
    identity = usage.current_identity.get()
    username = getattr(identity, "username", "") or "anonymous"
    role = getattr(identity, "role", "") or ""
    if draft.get("created_by") != username and role not in ("admin", "approver"):
        return "无权查看：仅创建人或审批角色可见"
    return preview_text(draft)


def confirm_pack_draft(draft_id: str, acknowledged_gaps="",
                       reason: str = "") -> str:
    """确认落包：仅创建人可发起；先校验缺口，再走审批后原子落盘。

    acknowledged_gaps 为审批人/创建人已逐项知悉的提示级缺口 ID，逗号分隔
    或列表；存在提示级缺口时，reason 必填。阻断级缺口或门禁 fail 直接拒绝。
    """
    draft = _load_draft(draft_id)
    if draft is None:
        return f"草稿 {draft_id} 不存在"
    identity = usage.current_identity.get()
    username = getattr(identity, "username", "") or "anonymous"
    if draft.get("created_by") != username:
        return "无权操作：仅创建人可确认落包"
    if draft.get("status") != "pending":
        return f"草稿状态为 {draft.get('status')}，不可确认"
    state = confirmation_state(draft)
    err = _confirmation_error(state, acknowledged_gaps, reason)
    if err:
        return err

    spec = dict(draft.get("spec") or {})
    spec["draft_id"] = draft_id
    overwrite = bool(draft.get("update_of"))
    tool = "update_pack" if overwrite else "create_pack"
    action = "更新落包" if overwrite else "落包"
    summary = str(draft.get("approval_summary") or "").strip()
    if not summary:
        summary = build_approval_summary(
            spec, draft.get("gaps") or [], draft.get("gates") or {},
            old=_base_spec_for(draft) if overwrite else None,
            update_of=str(draft.get("update_of") or ""))

    def _do():
        _store_gap_ack(draft, acknowledged_gaps, reason, username)
        msg = packs.write_pack_from_spec(spec, overwrite=overwrite)
        if "已落包" in msg or "已更新" in msg:
            draft["status"] = "confirmed"
            draft["confirmed_ts"] = time.time()
            draft["confirmed_by"] = username
            _drop_source_snapshot(draft)
            _save_draft(draft)
        return msg

    return approval.require_approval(
        tool, {"name": spec.get("name"), "draft_id": draft_id,
               "summary": _clip(summary, 700),
               "acknowledged_gaps": sorted(
                   _ack_ids(acknowledged_gaps) &
                   {i["id"] for i in state["advisory_gaps"]}),
               "gap_reason": str(reason or "").strip()[:500]},
        action, _do)


def discard_pack_draft(draft_id: str) -> str:
    draft = _load_draft(draft_id)
    if draft is None:
        return f"草稿 {draft_id} 不存在"
    identity = usage.current_identity.get()
    username = getattr(identity, "username", "") or "anonymous"
    if draft.get("created_by") != username:
        return "无权操作：仅创建人可丢弃"
    if draft.get("status") == "discarded":
        return "草稿已是放弃状态"
    if draft.get("status") == "confirmed":
        return "草稿已落包，不可丢弃（如需移除请走删除领域包流程）"
    draft["status"] = "discarded"
    draft["discarded_ts"] = time.time()
    _drop_source_snapshot(draft)
    _save_draft(draft)
    audit.log(username, getattr(identity, "role", "") or "", "放弃包草稿",
              draft_id, f"name={draft.get('name')}")
    return f"草稿 {draft_id}（{draft.get('name')}）已放弃"


def _env_consistency_issues(spec: dict) -> list[str]:
    """手工编辑后的三态/env 交叉校验（不重放文档，G2 另行处理）。"""
    issues = []
    env = spec.get("env") if isinstance(spec.get("env"), dict) else {}
    for m in (spec.get("models") or []):
        if not isinstance(m, dict):
            continue
        for t in (m.get("thresholds") or []):
            if not isinstance(t, dict):
                continue
            name = f"{m.get('id')}.{t.get('name')}"
            status = t.get("status")
            key = t.get("env")
            if status in ("provided", "legacy"):
                if not key:
                    issues.append(f"{name}: {status} 缺 env")
                elif str(key) not in env:
                    issues.append(f"{name}: env `{key}` 未登记在 spec.env")
            elif key:
                issues.append(f"{name}: {status} 阈值不应带 env（须为 null）")
    return issues


def edit_pack_draft(draft_id: str, spec_json) -> str:
    """编辑 pending 草稿的完整 spec（v0.49.0）：仅创建人；保存后复检门禁。"""
    draft = _load_draft(draft_id)
    if draft is None:
        return f"草稿 {draft_id} 不存在"
    identity = usage.current_identity.get()
    username = getattr(identity, "username", "") or "anonymous"
    if draft.get("created_by") != username:
        return "无权操作：仅创建人可编辑草稿"
    if draft.get("status") != "pending":
        return f"草稿状态为 {draft.get('status')}，不可编辑"
    if isinstance(spec_json, str):
        try:
            spec = json.loads(_strip_json_block(spec_json))
        except (json.JSONDecodeError, ValueError):
            return "编辑失败：spec 不是合法 JSON"
    elif isinstance(spec_json, dict):
        spec = json.loads(json.dumps(spec_json, ensure_ascii=False))
    else:
        return "编辑失败：spec 必须是 JSON 对象"
    if not isinstance(spec, dict):
        return "编辑失败：spec 必须是 JSON 对象"
    if str(spec.get("name") or "").strip().lower() != draft.get("name"):
        return (f"编辑失败：包名不可修改（草稿为 {draft.get('name')}）；"
                "如需改名请放弃后重新生成")
    spec.pop("draft_id", None)
    for key, typ, label in (("env", dict, "env"), ("tools", list, "tools"),
                            ("skills", list, "skills"),
                            ("models", list, "models")):
        if key in spec and not isinstance(spec[key], typ):
            return f"编辑失败：{label} 类型不正确"
    return _save_edited_spec(draft, spec, username,
                             getattr(identity, "role", "") or "")


_FIELD_TOP_KEYS = {
    "version", "description", "prompt", "permissions", "env",
    "requires_env", "requires_modules", "models", "tools", "skills",
}


def _set_spec_field(spec: dict, path: str, value) -> str:
    """按 a/b/0/c 路径修改 spec 的单个字段；返回空串表示成功。"""
    if not isinstance(path, str) or not path.strip():
        return "字段路径不能为空"
    parts = path.strip().strip("/").split("/")
    if len(parts) > 12 or any(not p or p in (".", "..") for p in parts):
        return f"字段路径非法：{path}"
    if parts[0] == "name":
        return "包名不可修改"
    if parts[0] not in _FIELD_TOP_KEYS:
        return f"不允许编辑字段：{parts[0]}"
    cur: object = spec
    for i, part in enumerate(parts[:-1]):
        if isinstance(cur, list):
            try:
                idx = int(part)
            except ValueError:
                return f"字段路径需要数组下标：{path}"
            if idx < 0 or idx >= len(cur):
                return f"数组下标越界：{path}"
            cur = cur[idx]
        elif isinstance(cur, dict):
            if part not in cur:
                return f"字段不存在：{'/'.join(parts[:i + 1])}"
            cur = cur[part]
        else:
            return f"字段路径无法继续：{path}"
    last = parts[-1]
    if isinstance(cur, list):
        try:
            idx = int(last)
        except ValueError:
            return f"字段路径需要数组下标：{path}"
        if idx < 0 or idx >= len(cur):
            return f"数组下标越界：{path}"
        if value is not None and not isinstance(
                value, (str, int, float, bool, list, dict)):
            return f"字段值类型不支持：{path}"
        cur[idx] = value
        return ""
    if not isinstance(cur, dict):
        return f"字段路径无法写入：{path}"
    if last == "name" and cur is spec:
        return "包名不可修改"
    if last not in cur and cur is not spec.get("env"):
        if len(parts) == 1 and last in _FIELD_TOP_KEYS:
            pass
        else:
            return f"字段不存在：{path}"
    if cur is spec.get("env"):
        if value is None:
            cur.pop(last, None)
            return ""
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(last)):
            return f"环境变量名非法：{last}"
    if last == "env" and value == "":
        value = None
    if value is not None and not isinstance(
            value, (str, int, float, bool, list, dict)):
        return f"字段值类型不支持：{path}"
    cur[last] = value
    return ""


_STRUCT_TOP_ARRAYS = {
    "models", "tools", "skills", "permissions", "requires_env",
    "requires_modules",
}
_STRUCT_ITEM_ARRAYS = {"thresholds", "formulas"}
_STRUCT_SCALAR_ARRAYS = {"permissions", "requires_env", "requires_modules"}


def _structure_array(spec: dict, path: str):
    """解析结构编辑的数组容器路径，返回 (array, key, error)。"""
    parts = str(path or "").strip().strip("/").split("/")
    if len(parts) == 1 and parts[0] in _STRUCT_TOP_ARRAYS:
        parent, key = spec, parts[0]
    elif (len(parts) == 3 and parts[0] == "models"
          and parts[1].isdigit() and parts[2] in _STRUCT_ITEM_ARRAYS):
        models = spec.get("models")
        if not isinstance(models, list):
            return None, "", "models 不是列表"
        idx = int(parts[1])
        if idx < 0 or idx >= len(models):
            return None, "", f"模型下标越界：{path}"
        model = models[idx]
        if not isinstance(model, dict):
            return None, "", f"模型不是对象：{path}"
        parent, key = model, parts[2]
    else:
        return None, "", (
            "结构调整只支持 models/tools/skills/permissions/requires_env/"
            "requires_modules 或 models/<下标>/thresholds|formulas")
    arr = parent.get(key)
    if arr is None:
        arr = []
        parent[key] = arr
    if not isinstance(arr, list):
        return None, "", f"{key} 不是列表"
    return arr, key, ""


def _structure_item_key(key: str, item) -> str:
    if key == "models":
        return str((item or {}).get("id") or "").strip()
    if key in ("tools", "skills", "thresholds", "formulas"):
        return str((item or {}).get("name") or "").strip()
    return ""


def _add_spec_item(spec: dict, path: str, value) -> str:
    """向受控数组追加一项；返回空串表示成功。"""
    arr, key, err = _structure_array(spec, path)
    if err:
        return err
    if key in _STRUCT_SCALAR_ARRAYS:
        if not isinstance(value, str) or not value.strip():
            return f"{key} 只能追加非空字符串"
    else:
        if not isinstance(value, dict):
            return f"{key} 只能追加对象"
        item_key = _structure_item_key(key, value)
        if not item_key:
            label = "id" if key == "models" else "name"
            return f"{key} 条目缺 {label}"
        if key == "tools" and not custom_tools.NAME_PATTERN.match(item_key):
            return "工具名只允许小写字母、数字、下划线，且以字母/下划线开头"
        if key == "skills" and not re.match(
                r"^[a-z0-9][a-z0-9-]{0,49}$", item_key.lower()):
            return "技能名只允许小写字母、数字、连字符"
        if path == "models" and len(arr) >= config.PACK_DRAFT_MAX_MODELS:
            return f"模型数不能超过 {config.PACK_DRAFT_MAX_MODELS} 个"
        if path == "tools" and len(arr) >= packs.SPEC_MAX_TOOLS:
            return f"工具数不能超过 {packs.SPEC_MAX_TOOLS} 个"
        if path == "skills" and len(arr) >= packs.SPEC_MAX_SKILLS:
            return f"技能数不能超过 {packs.SPEC_MAX_SKILLS} 个"
        existing = {
            _structure_item_key(key, x).lower()
            for x in arr if isinstance(x, dict)
        }
        if item_key.lower() in existing:
            return f"{key} 中已存在同名条目：{item_key}"
    arr.append(json.loads(json.dumps(value, ensure_ascii=False)))
    return ""


def _remove_spec_item(spec: dict, path: str) -> str:
    """从受控数组删除指定下标；返回空串表示成功。"""
    parts = str(path or "").strip().strip("/").split("/")
    if len(parts) < 2 or not parts[-1].isdigit():
        return "删除路径必须指向数组下标"
    parent_path = "/".join(parts[:-1])
    arr, key, err = _structure_array(spec, parent_path)
    if err:
        return err
    idx = int(parts[-1])
    if idx < 0 or idx >= len(arr):
        return f"数组下标越界：{path}"
    del arr[idx]
    return ""


def _edit_gaps(spec: dict, draft: dict, gates: dict,
               base_spec: dict | None, doc_norm: str,
               doc_why: str) -> tuple[list[str], str]:
    """按编辑后的 spec 重算文档缺口，不修改 spec 本身。

    在副本上重跑三态后处理，避免把手工 env 修改/删除又回填回去；同时把
    当前门禁里可归为缺口的 G2/G3/规则模型丢失重新拼进来。
    """
    if not doc_norm:
        return list(draft.get("gaps") or []), doc_why or "缺少源文档快照"
    _, gaps = _postprocess_spec(
        json.loads(json.dumps(spec, ensure_ascii=False)),
        doc_norm, base_spec, backfill_percent=False)
    g2 = gates.get("G2") or {}
    if g2.get("status") == "fail":
        issues = "；".join(
            str(x)[:200] for x in (g2.get("issues") or [])[:3])
        gaps.append("G2 溯源未通过（source_quote 未逐字命中）："
                    + (issues or "未返回详情"))
    syntax = _tool_syntax_issues(spec)
    if syntax:
        gaps.append("工具代码语法错误（G3）：" + "；".join(syntax[:3]))
    if base_spec is not None:
        old_models, old_thresholds = _rule_stats(base_spec)
        new_models, new_thresholds = _rule_stats(spec)
        if old_models and ((not new_models)
                           or (old_thresholds and not new_thresholds)):
            gaps.append(
                "更新稿未保留既有规则模型（旧包 "
                f"{old_models} 个模型 / {old_thresholds} 个阈值），"
                "落包会被阻止；请补齐 models 或放弃")
    return gaps, ""


def _save_edited_spec(draft: dict, spec: dict, username: str, role: str,
                      note: str = "") -> str:
    """复检并保存编辑后的 spec，同时刷新 diff 与审批摘要。"""
    draft_id = str(draft.get("draft_id") or "")
    if str(spec.get("name") or "").strip().lower() != draft.get("name"):
        return (f"编辑失败：包名不可修改（草稿为 {draft.get('name')}）；"
                "如需改名请放弃后重新生成")
    for key, typ, label in (("env", dict, "env"), ("tools", list, "tools"),
                            ("skills", list, "skills"),
                            ("models", list, "models")):
        if key in spec and not isinstance(spec[key], typ):
            return f"编辑失败：{label} 类型不正确"
    _normalize_spec_math(spec)
    env = spec.get("env")
    if not isinstance(env, dict):
        env = {}
        spec["env"] = env
    packs._backfill_threshold_values(spec.get("models") or [], env,
                                     fill_env=False)
    spec_bytes = json.dumps(spec, ensure_ascii=False).encode("utf-8")
    if len(spec_bytes) > config.PACK_DRAFT_MAX_TOTAL_BYTES:
        return (f"编辑失败：草稿超过 "
                f"{config.PACK_DRAFT_MAX_TOTAL_BYTES // 1024}KB 上限")

    old_models = json.dumps((draft.get("spec") or {}).get("models") or [],
                            ensure_ascii=False, sort_keys=True)
    new_models = json.dumps(spec.get("models") or [],
                            ensure_ascii=False, sort_keys=True)
    old_g2 = (draft.get("gates") or {}).get("G2")
    doc_norm, doc_why = _draft_doc_norm(draft)
    base_spec = _base_spec_for(draft)
    if old_models == new_models and old_g2 is not None:
        g2 = old_g2
    elif doc_norm:
        g2 = gate_traceability(spec, doc_norm)
    else:
        g2 = {"status": "skipped", "issues": [
            doc_why or "草稿缺少源文档快照，G2 无法复检；请重新生成草稿"]}
    legacy = bool(draft.get("legacy_target")) or _has_legacy_thresholds(spec)
    g1 = gate_structure(spec, legacy)
    env_issues = _env_consistency_issues(spec)
    if env_issues:
        g1 = {"status": "fail", "issues": (g1.get("issues") or []) + env_issues}
    gates = {
        "G1": g1,
        "G2": g2,
        "G3": gate_code(spec, legacy),
        "G4": ({"status": "skipped",
                "issues": ["既有包工具需要业务输入，未做空参冒烟"]}
               if legacy else gate_sandbox(spec)),
        "G5": gate_formula(spec),
    }
    draft["spec"] = spec
    draft["gates"] = gates
    gaps, gap_why = _edit_gaps(spec, draft, gates, base_spec, doc_norm,
                               doc_why)
    draft["gaps"] = gaps
    draft.pop("gap_ack", None)
    _ensure_gap_items(draft)
    draft["edited_ts"] = time.time()
    draft["edited_by"] = username
    _refresh_draft_change(draft)
    try:
        _save_draft(draft)
    except OSError:
        return "编辑失败：草稿写入失败"
    audit.log(username, role, "编辑包草稿", draft_id,
              f"name={draft.get('name')} bytes={len(spec_bytes)}"
              + (f" {note}" if note else ""))
    failed = [g for g, r in gates.items() if r.get("status") == "fail"]
    gate_line = _gate_line(gates)
    msg = (f"草稿 {draft_id} 已保存{'：' + note if note else ''}"
           f"（编辑人 {username}）\n"
           f"五道门：{gate_line}")
    if gap_why:
        msg += f"\n缺口未重算：{gap_why}"
    else:
        msg += f"\n缺口已重算：{len(gaps)} 项"
    if failed:
        msg += f"\n⚠️ 未通过的门：{'、'.join(failed)}（预览可看详情）"
    return msg


def edit_pack_draft_fields(draft_id: str, edits) -> str:
    """按字段路径批量编辑 pending 草稿（v0.51.0），只允许创建人。

    v0.52.0 起支持 op：set（默认）/ add（向受控数组追加）/ remove（删除
    数组元素），用于控制台结构编辑。
    """
    draft = _load_draft(draft_id)
    if draft is None:
        return f"草稿 {draft_id} 不存在"
    identity = usage.current_identity.get()
    username = getattr(identity, "username", "") or "anonymous"
    if draft.get("created_by") != username:
        return "无权操作：仅创建人可编辑草稿"
    if draft.get("status") != "pending":
        return f"草稿状态为 {draft.get('status')}，不可编辑"
    if not isinstance(edits, list) or not edits:
        return "编辑失败：没有字段修改"
    if len(edits) > 200:
        return "编辑失败：单次最多修改 200 个字段"
    spec = json.loads(json.dumps(draft.get("spec") or {},
                                 ensure_ascii=False))
    field_ops = 0
    struct_ops = 0
    for e in edits:
        if not isinstance(e, dict):
            return "编辑失败：字段修改项必须是对象"
        path = e.get("path")
        op = str(e.get("op") or "set").strip().lower()
        if op == "set":
            err = _set_spec_field(spec, str(path or ""), e.get("value"))
            if not err:
                field_ops += 1
        elif op == "add":
            err = _add_spec_item(spec, str(path or ""), e.get("value"))
            if not err:
                struct_ops += 1
        elif op == "remove":
            err = _remove_spec_item(spec, str(path or ""))
            if not err:
                struct_ops += 1
        else:
            return f"编辑失败：不支持的编辑操作 {op}"
        if err:
            return f"编辑失败：{err}"
    _sync_env_value_edits(spec, edits)
    notes = []
    if field_ops:
        notes.append(f"{field_ops} 项字段修改")
    if struct_ops:
        notes.append(f"{struct_ops} 项结构调整")
    return _save_edited_spec(draft, spec, username,
                             getattr(identity, "role", "") or "",
                             note=" + ".join(notes))


def _sync_env_value_edits(spec: dict, edits) -> None:
    """编辑 env 时同步对应阈值的 value；编辑阈值 value 时同步 env。

    保证同一阈值两侧的数值一致，diff 与审批摘要只显示一条变化。
    """
    env = spec.get("env")
    if not isinstance(env, dict):
        env = {}
    for e in edits:
        if not isinstance(e, dict) or \
                str(e.get("op") or "set").strip().lower() != "set":
            continue
        path = str(e.get("path") or "")
        value = packs._threshold_number(e.get("value"))
        if path.startswith("env/"):
            key = path.split("/", 1)[1].strip()
            if not key or value is None:
                continue
            for model in (spec.get("models") or []):
                if not isinstance(model, dict):
                    continue
                for t in (model.get("thresholds") or []):
                    if isinstance(t, dict) and \
                            str(t.get("env") or "").strip() == key:
                        t["value"] = value
        else:
            match = re.fullmatch(
                r"models/(\d+)/thresholds/(\d+)/value", path)
            if not match or value is None:
                continue
            models = spec.get("models") or []
            mi, ti = int(match.group(1)), int(match.group(2))
            if mi >= len(models) or not isinstance(models[mi], dict):
                continue
            thresholds = models[mi].get("thresholds") or []
            if ti >= len(thresholds) or not \
                    isinstance(thresholds[ti], dict):
                continue
            key = str(thresholds[ti].get("env") or "").strip()
            if key:
                env[key] = value


# ---------------------------------------------------------------- 控制台通道

def confirm_pack_draft_console(draft_id: str, identity,
                               acknowledged_gaps=None,
                               reason: str = "") -> dict:
    """控制台确认落包（v0.48.0 阶段4）：审批人/管理员代批通道。

    对话路径走 approval.require_approval 中断审批；控制台不在图上下文，
    无法中断恢复，故采用「审批人/管理员 + 非创建人本人」双条件作为人工审批
    （禁自审自批，与 /api/approve 决议口径一致），全程审计。开放模式
    （auth 未启用，本机开发）视为管理员直接放行。v0.58.0 起确认前校验
    缺口：阻断项直接拒绝，提示项须逐项知悉并填写理由。
    """
    draft = _load_draft(draft_id)
    if draft is None:
        return {"status": 404, "error": "draft_not_found"}
    if draft.get("status") != "pending":
        return {"status": 409, "error": f"草稿状态为 {draft.get('status')}，不可确认"}
    username = getattr(identity, "username", "") or ""
    role = getattr(identity, "role", "") or ""
    if auth.enabled():
        if role not in ("admin", "approver"):
            return {"status": 403,
                    "error": "落包须由审批人/管理员确认（对话内走审批卡片）"}
        if draft.get("created_by") == username:
            return {"status": 403,
                    "error": "禁止自审自批：创建人请在对话中发起确认，由他人批准"}
    state = confirmation_state(draft)
    if state["blockers"]:
        return {"status": 409, "error": "存在阻断项，不能落包",
                "blocking": state["blockers"],
                "gap_items": state["gap_items"]}
    acked = _ack_ids(acknowledged_gaps)
    unacked = [i for i in state["advisory_gaps"]
               if i["id"] not in acked]
    if unacked:
        return {"status": 409,
                "error": f"还有 {len(unacked)} 项提示级缺口未确认",
                "unacknowledged": unacked,
                "gap_items": state["gap_items"]}
    if state["advisory_gaps"]:
        text = str(reason or "").strip()
        if len(text) < 2:
            return {"status": 400,
                    "error": "确认提示级缺口时必须填写理由（至少 2 个字）",
                    "gap_items": state["gap_items"]}
        if len(text) > 500:
            return {"status": 400,
                    "error": "确认理由不能超过 500 字",
                    "gap_items": state["gap_items"]}
    spec = dict(draft.get("spec") or {})
    spec["draft_id"] = draft_id
    overwrite = bool(draft.get("update_of"))
    msg = packs.write_pack_from_spec(spec, overwrite=overwrite)
    if "已落包" not in msg and "已更新" not in msg:
        return {"status": 400, "error": msg}
    _store_gap_ack(draft, acknowledged_gaps, reason, username)
    draft["status"] = "confirmed"
    draft["confirmed_ts"] = time.time()
    draft["confirmed_by"] = username or "anonymous"
    draft["confirmed_via"] = "console"
    _drop_source_snapshot(draft)
    _save_draft(draft)
    audit.log(username or "anonymous", role,
              "控制台审批更新落包" if overwrite else "控制台审批落包", draft_id,
              f"name={draft.get('name')} by={draft.get('created_by')} "
              f"ack_gaps={len(_ack_ids(acknowledged_gaps))} "
              f"reason={_clip(reason, 120)}")
    return {"status": 200, "message": msg,
            "gap_ack": draft.get("gap_ack")}


def draft_detail(draft_id: str, identity) -> dict:
    """控制台详情：创建人本人或审批角色可见；字段白名单 + Markdown 预览文本。"""
    draft = _load_draft(draft_id)
    if draft is None:
        return {"status": 404, "error": "draft_not_found"}
    username = getattr(identity, "username", "") or ""
    role = getattr(identity, "role", "") or ""
    is_owner = draft.get("created_by") == username
    is_approver = role in ("admin", "approver")
    if auth.enabled() and not (is_owner or is_approver):
        return {"status": 404, "error": "draft_not_found"}
    src = draft.get("source") or {}
    state = confirmation_state(draft)
    payload = {k: draft.get(k) for k in (
        "draft_id", "name", "description", "status", "created_ts",
        "created_by", "gaps", "gap_items", "gates", "confirmed_by",
        "confirmed_ts",
        "confirmed_via", "update_of", "diff", "approval_summary",
        "edited_ts", "edited_by", "metrics", "gap_ack")}
    payload["source"] = {k: src.get(k) for k in ("path", "sha256", "chars")}
    payload["spec"] = draft.get("spec") or {}
    if not str(payload.get("approval_summary") or "").strip():
        payload["approval_summary"] = build_approval_summary(
            payload["spec"], draft.get("gaps") or [],
            draft.get("gates") or {},
            old=_base_spec_for(draft) if draft.get("update_of") else None,
            update_of=str(draft.get("update_of") or ""))
    payload["preview"] = preview_text(draft)
    payload["can_edit"] = bool(
        draft.get("status") == "pending"
        and (not auth.enabled() or is_owner))
    payload["can_confirm"] = bool(
        draft.get("status") == "pending"
        and (not auth.enabled() or (is_approver and not is_owner)))
    payload["gap_items"] = state["gap_items"]
    payload["blocking_gaps"] = state["blocking_gaps"]
    payload["advisory_gaps"] = state["advisory_gaps"]
    payload["unacknowledged_gaps"] = state["unacknowledged_gaps"]
    payload["confirm_blockers"] = state["blockers"]
    payload["requires_gap_ack"] = state["requires_ack"]
    payload["can_confirm_now"] = bool(
        payload["can_confirm"] and state["can_confirm"])
    payload["can_discard"] = bool(
        draft.get("status") == "pending"
        and (not auth.enabled() or is_owner))
    return {"status": 200, "draft": payload}


def list_drafts_for(identity) -> list[dict]:
    """控制台清单：user 仅本人草稿；approver/admin 与开放模式看全部。"""
    username = getattr(identity, "username", "") or ""
    role = getattr(identity, "role", "") or ""
    all_drafts = list_drafts()
    if not auth.enabled() or role in ("admin", "approver"):
        return all_drafts
    return [d for d in all_drafts if d.get("created_by") == username]


def list_pack_drafts() -> str:
    drafts = list_drafts()
    if not drafts:
        return "当前没有包草稿"
    lines = ["包草稿列表："]
    for d in drafts:
        items = _gap_items_from_texts(d.get("gaps") or [])
        blocking = sum(1 for x in items if x["severity"] == "blocking")
        lines.append(
            f"- {d['draft_id']}「{d.get('name')}」[{d.get('status')}] "
            f"by {d.get('created_by')}"
            + (f" [更新 {d.get('update_of')}]" if d.get("update_of") else "")
            + (f" gaps={len(items)}" if items else "")
            + (f" blocking={blocking}" if blocking else ""))
    return "\n".join(lines)

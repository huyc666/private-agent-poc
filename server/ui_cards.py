"""对话内受约束生成式卡片协议与 schema 白名单校验（PLAN 20.1 / v0.95）。"""
from __future__ import annotations

import json
import logging
import math
import re

logger = logging.getLogger(__name__)

UI_CARD_TAG = "pap-ui-card"
MAX_CARDS_PER_MESSAGE = 8
CARD_TYPES = {"stat_group", "table", "bar_chart", "form"}

_UI_CARD_RE = re.compile(r"<pap-ui-card>(.*?)</pap-ui-card>", re.S)
_FIELD_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,31}$")
_FIELD_TYPES = {"text", "number", "select", "textarea"}


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _str(v, path: str, max_len: int, allow_empty: bool = False) -> str:
    if not isinstance(v, str):
        raise ValueError(f"{path} 必须是字符串")
    if len(v) > max_len:
        raise ValueError(f"{path} 长度不能超过 {max_len}")
    if not allow_empty and not v.strip():
        raise ValueError(f"{path} 不能为空")
    return v


def _keys(d: dict, allowed: set[str], path: str) -> None:
    if not isinstance(d, dict):
        raise ValueError(f"{path} 必须是对象")
    extra = set(d) - allowed
    if extra:
        raise ValueError(f"{path} 含未知字段：{', '.join(sorted(str(k) for k in extra))}")


def _common(card: dict, allowed: set[str]) -> tuple[dict, str, str | None]:
    _keys(card, allowed | {"type", "title", "note"}, "card")
    ctype = card.get("type")
    if ctype not in CARD_TYPES:
        raise ValueError(f"card.type 不在白名单内：{ctype!r}")
    title = _str(card.get("title"), "card.title", 80)
    note = card.get("note")
    if note is not None:
        note = _str(note, "card.note", 200, allow_empty=True)
    out: dict = {"type": ctype, "title": title}
    if note is not None:
        out["note"] = note
    return out, ctype, note


def validate_card(card: dict) -> dict:
    """校验并返回规范化后的卡片 dict（补默认值、剔除空 options）；非法抛 ValueError。"""
    if not isinstance(card, dict):
        raise ValueError("card 必须是对象")
    ctype = card.get("type")
    extra_keys = {
        "stat_group": {"items"},
        "table": {"columns", "rows", "sortable"},
        "bar_chart": {"items", "unit"},
        "form": {"fields", "submit_label"},
    }.get(ctype, set())
    out, ctype, _ = _common(card, extra_keys)

    if ctype == "stat_group":
        items = card.get("items")
        if not isinstance(items, list) or not (1 <= len(items) <= 12):
            raise ValueError("card.items 必须为 1-12 项数组")
        norm_items = []
        for i, it in enumerate(items):
            p = f"card.items[{i}]"
            _keys(it, {"label", "value", "delta", "unit"}, p)
            label = _str(it.get("label"), f"{p}.label", 40)
            value = it.get("value")
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                raise ValueError(f"{p}.value 必须是字符串或数值（非 bool）")
            if isinstance(value, str):
                value = _str(value, f"{p}.value", 40, allow_empty=True)
            elif not _is_num(value) or len(str(value)) > 40:
                raise ValueError(f"{p}.value 数值非法")
            ni = {"label": label, "value": value}
            for opt in ("delta", "unit"):
                if it.get(opt) is not None:
                    lim = 40 if opt == "delta" else 16
                    ni[opt] = _str(it[opt], f"{p}.{opt}", lim, allow_empty=True)
            norm_items.append(ni)
        out["items"] = norm_items
    elif ctype == "table":
        cols = card.get("columns")
        if not isinstance(cols, list) or not (1 <= len(cols) <= 30):
            raise ValueError("card.columns 必须为 1-30 列数组")
        norm_cols = [_str(c, f"card.columns[{i}]", 40) for i, c in enumerate(cols)]
        if len(set(norm_cols)) != len(norm_cols):
            raise ValueError("card.columns 列名不能重复")
        rows = card.get("rows")
        if not isinstance(rows, list) or len(rows) > 200:
            raise ValueError("card.rows 必须为不超过 200 行的数组")
        norm_rows = []
        for ri, row in enumerate(rows):
            if not isinstance(row, list) or len(row) != len(norm_cols):
                raise ValueError(f"card.rows[{ri}] 长度须等于列数 {len(norm_cols)}")
            nr = []
            for ci, cell in enumerate(row):
                if cell is None or isinstance(cell, bool) or _is_num(cell):
                    nr.append(cell)
                elif isinstance(cell, str):
                    nr.append(_str(cell, f"card.rows[{ri}][{ci}]", 200, allow_empty=True))
                else:
                    raise ValueError(f"card.rows[{ri}][{ci}] 仅支持标量值")
            norm_rows.append(nr)
        sortable = card.get("sortable", True)
        if not isinstance(sortable, bool):
            raise ValueError("card.sortable 必须是布尔值")
        out.update(columns=norm_cols, rows=norm_rows, sortable=sortable)
    elif ctype == "bar_chart":
        if card.get("unit") is not None:
            out["unit"] = _str(card["unit"], "card.unit", 16, allow_empty=True)
        items = card.get("items")
        if not isinstance(items, list) or not (1 <= len(items) <= 30):
            raise ValueError("card.items 必须为 1-30 项数组")
        norm_items = []
        for i, it in enumerate(items):
            p = f"card.items[{i}]"
            _keys(it, {"label", "value"}, p)
            label = _str(it.get("label"), f"{p}.label", 40)
            value = it.get("value")
            if not _is_num(value) or value < 0:
                raise ValueError(f"{p}.value 必须为非负有限数值（非 bool）")
            norm_items.append({"label": label, "value": value})
        out["items"] = norm_items
    elif ctype == "form":
        sl = card.get("submit_label", "发送")
        out["submit_label"] = _str(sl, "card.submit_label", 16)
        fields = card.get("fields")
        if not isinstance(fields, list) or not (1 <= len(fields) <= 20):
            raise ValueError("card.fields 必须为 1-20 项数组")
        seen_names = set()
        norm_fields = []
        for i, f in enumerate(fields):
            p = f"card.fields[{i}]"
            _keys(f, {"name", "label", "type", "required", "placeholder",
                      "options", "default"}, p)
            name = f.get("name")
            if not isinstance(name, str) or not _FIELD_NAME_RE.match(name):
                raise ValueError(f"{p}.name 须匹配 ^[a-zA-Z][a-zA-Z0-9_]{{0,31}}$")
            if name in seen_names:
                raise ValueError(f"{p}.name 重复：{name}")
            seen_names.add(name)
            ftype = f.get("type")
            if ftype not in _FIELD_TYPES:
                raise ValueError(f"{p}.type 不在白名单内：{ftype!r}")
            label = _str(f.get("label"), f"{p}.label", 40)
            nf = {"name": name, "label": label, "type": ftype}
            req = f.get("required", False)
            if not isinstance(req, bool):
                raise ValueError(f"{p}.required 必须是布尔值")
            nf["required"] = req
            if f.get("placeholder") is not None:
                nf["placeholder"] = _str(f["placeholder"], f"{p}.placeholder", 80, allow_empty=True)
            if f.get("default") is not None:
                nf["default"] = _str(f["default"], f"{p}.default", 200, allow_empty=True)
            if ftype == "select":
                opts = f.get("options")
                if (not isinstance(opts, list) or not (1 <= len(opts) <= 50)):
                    raise ValueError(f"{p}.options select 必填 1-50 项字符串数组")
                nf["options"] = [
                    _str(o, f"{p}.options[{oi}]", 60) for oi, o in enumerate(opts)
                ]
            elif f.get("options") not in (None, []):
                raise ValueError(f"{p}.options 非 select 类型只能为空数组或省略")
            norm_fields.append(nf)
        out["fields"] = norm_fields
    return out


def build_tool_output(card: dict) -> str:
    norm = validate_card(card)
    payload = json.dumps({"cards": [norm]}, ensure_ascii=False)
    return f"已生成 {norm['type']} 卡片：{norm['title']}\n<pap-ui-card>{payload}</pap-ui-card>"


def parse_ui_cards(text: str) -> tuple[str, list[dict]]:
    """剥离所有完整 <pap-ui-card> 块；只返回通过 schema 校验的卡片。"""
    if not text or "<pap-ui-card>" not in text:
        return text, []
    cards: list[dict] = []
    for m in _UI_CARD_RE.finditer(text):
        try:
            data = json.loads(m.group(1))
            raw_cards = data.get("cards") if isinstance(data, dict) else None
            if not isinstance(raw_cards, list):
                raise ValueError("缺少 cards 数组")
            for raw in raw_cards:
                try:
                    cards.append(validate_card(raw))
                except ValueError as e:
                    logger.warning("[ui_cards] 丢弃非法卡片：%s", e)
        except (ValueError, TypeError) as e:
            logger.warning("[ui_cards] 解析卡片块失败：%s", e)
    clean = _UI_CARD_RE.sub("", text)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, cards

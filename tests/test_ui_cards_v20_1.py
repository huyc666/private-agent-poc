"""PLAN 20.1 对话内受约束生成式卡片（v0.95）验收测试。"""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

ROOT = Path(__file__).resolve().parents[1]


def _uc():
    return importlib.import_module("server.ui_cards")


def _valid_cards() -> list[dict]:
    return [
        {"type": "stat_group", "title": "费用总览",
         "items": [{"label": "报销总额", "value": 12800, "unit": "元", "delta": "+12%"},
                   {"label": "单据数", "value": "36"}]},
        {"type": "table", "title": "部门明细",
         "columns": ["部门", "金额"], "rows": [["研发", 8200], ["市场", 4600]]},
        {"type": "bar_chart", "title": "月度对比", "unit": "万元",
         "items": [{"label": "1月", "value": 12}, {"label": "2月", "value": 18}]},
        {"type": "form", "title": "补充查询条件",
         "fields": [{"name": "dept", "label": "部门", "type": "select",
                     "required": True, "options": ["研发", "市场"]},
                    {"name": "keyword", "label": "关键词", "type": "text",
                     "placeholder": "可选"}]},
    ]


# ---------------------------------------------------------------- AC1–AC3 服务端 schema 与工具


def test_ac1_valid_cards_and_tool_registration():
    uc = _uc()
    from server import tools_admin

    cards = _valid_cards()
    for raw in cards:
        norm = uc.validate_card(raw)
        assert isinstance(norm, dict) and norm["type"] == raw["type"]
        assert norm is not raw
    assert uc.validate_card(cards[1])["sortable"] is True
    assert uc.validate_card(cards[3])["submit_label"] == "发送"
    assert uc.validate_card(cards[3])["fields"][1]["required"] is False

    out = uc.build_tool_output(cards[0])
    assert out.startswith("已生成 stat_group 卡片：") and "<pap-ui-card>" in out
    clean, parsed = uc.parse_ui_cards(out)
    assert clean == "已生成 stat_group 卡片：费用总览"
    assert parsed == [uc.validate_card(cards[0])]

    fn_names = [getattr(f, "__name__", "") for f in tools_admin.BUILTIN_TOOLS]
    assert "render_ui_card" in fn_names
    lc = [t for t in tools_admin.builtin_langchain_tools() if t.name == "render_ui_card"]
    assert len(lc) == 1
    tool_out = lc[0].invoke({"card": cards[2]})
    assert "<pap-ui-card>" in tool_out and "月度对比" in tool_out


def test_ac2_rejects_unknown_type_and_extra_keys():
    uc = _uc()
    from server.tools_builtin import render_ui_card

    bad_cards = [
        {"type": "iframe", "title": "x"},
        {"type": "stat_group", "title": "x", "onclick": "alert(1)",
         "items": [{"label": "a", "value": 1}]},
        {"type": "table", "title": "x", "columns": ["a"], "rows": [["b"]],
         "html": "<script>1</script>"},
        {"type": "bar_chart", "title": "x", "url": "https://evil.example",
         "items": [{"label": "a", "value": 1}]},
        {"type": "form", "title": "x", "action": "https://evil.example", "fields": [
            {"name": "a", "label": "A", "type": "text"}]},
        {"type": "form", "title": "x", "fields": [
            {"name": "a", "label": "A", "type": "file"}]},
        {"type": "form", "title": "x", "fields": [
            {"name": "a", "label": "A", "type": "text", "method": "POST"}]},
        {"type": "stat_group", "title": "x", "items": [
            {"label": "a", "value": 1, "extra": "no"}]},
    ]
    for bad in bad_cards:
        with pytest.raises(ValueError):
            uc.validate_card(bad)
        out = render_ui_card(bad)
        assert "卡片生成失败（未生成卡片）" in out
        assert "<pap-ui-card>" not in out


def test_ac3_enforces_limits_and_numeric_rules():
    uc = _uc()

    def invalid(card):
        with pytest.raises(ValueError):
            uc.validate_card(card)

    invalid({"type": "table", "title": "x" * 81, "columns": ["a"], "rows": []})
    invalid({"type": "table", "title": "x", "columns": ["a"], "rows": [["y" * 201]]})
    invalid({"type": "table", "title": "x", "columns": ["a"] * 31, "rows": []})
    invalid({"type": "table", "title": "x", "columns": ["a", "a"], "rows": []})
    invalid({"type": "table", "title": "x", "columns": ["a"],
             "rows": [[i] for i in range(201)]})
    invalid({"type": "table", "title": "x", "columns": ["a"], "rows": [[float("nan")]]})
    invalid({"type": "table", "title": "x", "columns": ["a"], "rows": [[{"k": 1}]]})
    invalid({"type": "stat_group", "title": "x", "items": []})
    invalid({"type": "bar_chart", "title": "x", "items": [{"label": "a", "value": -1}]})
    invalid({"type": "bar_chart", "title": "x", "items": [{"label": "a", "value": True}]})
    invalid({"type": "bar_chart", "title": "x", "items": [{"label": "a", "value": float("nan")}]})
    invalid({"type": "bar_chart", "title": "x", "items": []})
    invalid({"type": "form", "title": "x", "fields": [
        {"name": "1bad", "label": "A", "type": "text"}]})
    invalid({"type": "form", "title": "x", "fields": [
        {"name": "dup", "label": "A", "type": "text"},
        {"name": "dup", "label": "B", "type": "text"}]})
    invalid({"type": "form", "title": "x", "fields": [
        {"name": "ok", "label": "A", "type": "select"}]})

    norm_form = uc.validate_card({"type": "form", "title": "x", "fields": [
        {"name": "ok", "label": "A", "type": "text", "options": []}]})
    assert "options" not in norm_form["fields"][0]

    good = _valid_cards()[1]
    mixed = (
        "前文\n<pap-ui-card>{bad json</pap-ui-card>\n"
        + uc.build_tool_output(good)
        + "\n<pap-ui-card>{\"cards\":[{\"type\":\"bad\",\"title\":\"t\"}]}</pap-ui-card>"
    )
    clean, cards = uc.parse_ui_cards(mixed)
    assert "<pap-ui-card>" not in clean and "</pap-ui-card>" not in clean
    assert "前文" in clean and "已生成 table 卡片" in clean
    assert len(cards) == 1 and cards[0]["title"] == "部门明细"


# ---------------------------------------------------------------- AC4 streaming 隔离


class _ScriptAgent:
    def __init__(self, events):
        self.events = events

    async def astream_events(self, payload, config=None, version="v2"):
        for ev in self.events:
            yield ev

    async def aget_state(self, cfg):
        return SimpleNamespace(tasks=[])


async def _noop_async(*args, **kwargs):
    return None


def _run_stream(events, monkeypatch):
    from server import agent, config
    from server.agent import streaming as st
    from server.state import STATE

    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(STATE, "llm", None, raising=False)
    monkeypatch.setattr(STATE, "agent", _ScriptAgent(events), raising=False)
    monkeypatch.setattr(st, "_runtime", SimpleNamespace(maybe_reload_custom_tools=lambda: None))
    monkeypatch.setattr(st._compaction, "prepare_compaction", _noop_async)

    async def _collect():
        return [ev async for ev in agent.stream_reply(
            [{"role": "user", "content": "hi"}], session_id="s-card", user_id="u1")]

    return asyncio.run(_collect())


def test_ac4_streaming_extracts_only_render_ui_card(monkeypatch):
    uc = _uc()
    payload = uc.build_tool_output(_valid_cards()[2])
    events = [
        {"event": "on_tool_end", "name": "render_ui_card",
         "data": {"output": ToolMessage(content=payload, tool_call_id="c1")}},
        {"event": "on_tool_end", "name": "other_tool",
         "data": {"output": ToolMessage(content=payload, tool_call_id="c2")}},
        {"event": "on_chat_model_stream", "tags": [],
         "data": {"chunk": __import__("langchain_core.messages", fromlist=["AIMessageChunk"]).AIMessageChunk(content="<pap-ui-card>raw</pap-ui-card>")}},
    ]
    out = _run_stream(events, monkeypatch)
    ui_events = [e for e in out if e["type"] == "ui_card"]
    assert len(ui_events) == 1
    assert ui_events[0]["card"]["title"] == "月度对比"
    tool_ends = [e for e in out if e["type"] == "tool" and e.get("status") == "end"
                 and e.get("name") == "render_ui_card"]
    assert all("<pap-ui-card>" not in e["result"] for e in tool_ends)
    assert any("raw" in e.get("content", "") for e in out if e["type"] == "token")


# ---------------------------------------------------------------- AC5 持久化兼容


def test_ac5_extra_roundtrip_and_legacy_list_compat(monkeypatch):
    from server import sessions

    sessions.append("s1", "u1", "assistant", "新格式",
                    extra=json.dumps({"citations": [], "ui_cards": _valid_cards()[:2]},
                                     ensure_ascii=False))
    legacy_cites = [{"kb": "common", "doc": "a.md", "label": "a"}]
    sessions.append("s1", "u1", "assistant", "旧格式",
                    extra=json.dumps(legacy_cites, ensure_ascii=False))
    sessions.append("s1", "u1", "assistant", "坏 JSON", extra="{broken")

    msgs = sessions.history("s1")
    assert msgs[0]["citations"] == [] and len(msgs[0]["ui_cards"]) == 2
    assert msgs[1]["citations"] == legacy_cites and "ui_cards" not in msgs[1]
    assert msgs[2]["citations"] == [] and "ui_cards" not in msgs[2]


# ---------------------------------------------------------------- AC6 静态提示


def test_ac6_ui_card_prompt_in_static_prompt(monkeypatch):
    from server import config
    from server.agent import runtime

    assert isinstance(config.UI_CARD_PROMPT, str) and config.UI_CARD_PROMPT
    for name in ("stat_group", "table", "bar_chart", "form"):
        assert name in config.UI_CARD_PROMPT
    assert "<pap-ui-card>" in config.UI_CARD_PROMPT

    src = Path(runtime.__file__).read_text(encoding="utf-8")
    assert src.count("config.UI_CARD_PROMPT") >= 2
    monkeypatch.setattr(config, "SYSTEM_PROMPT", "自定义系统提示")
    combined = (config.SYSTEM_PROMPT + config.UPLOAD_PROMPT
                + config.WORKFLOW_PROMPT + config.KB_QA_PROMPT + config.UI_CARD_PROMPT)
    assert "自定义系统提示" in combined and config.UI_CARD_PROMPT in combined


# ---------------------------------------------------------------- 前端 Node 子进程


DOM_STUB = r"""
class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = []; this.childNodes = this.children;
    this.parentNode = null; this.attributes = {}; this.dataset = {};
    this.style = {}; this.listeners = {}; this._text = '';
    this.value = ''; this.disabled = false;
    const self = this;
    this.classList = {
      _s: new Set(),
      add(...cs) { cs.forEach(c => self.classList._s.add(c)); },
      remove(...cs) { cs.forEach(c => self.classList._s.delete(c)); },
      contains(c) { return self.classList._s.has(c); },
    };
  }
  get className() { return Array.from(this.classList._s).join(' '); }
  set className(v) { this.classList._s = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this._text = String(v); this.children.length = 0; }
  appendChild(c) { this.children.push(c); c.parentNode = this; return c; }
  append(...cs) { cs.forEach(c => this.appendChild(c)); }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); }
  dispatchEvent(ev) {
    ev.preventDefault = ev.preventDefault || (() => { ev.defaultPrevented = true; });
    for (const fn of (this.listeners[ev.type] || [])) fn(ev);
    return true;
  }
}
globalThis.document = {
  createElement: (t) => new El(t),
  createTextNode: (s) => { const e = new El('#text'); e._text = String(s); return e; },
};
globalThis.window = {};
function allNodes(root) {
  const out = [root];
  for (const c of root.children) out.push(...allNodes(c));
  return out;
}
"""


def _run_node(tmp_path: Path, body: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js 不可用")
    script = tmp_path / "check.mjs"
    mod_url = (ROOT / "web/assets/chat/ui-cards.js").as_uri()
    script.write_text(
        f"{DOM_STUB}\nconst mod = await import({json.dumps(mod_url)});\n"
        f"const {{ validateClientCard, renderUiCards }} = mod;\n{body}\n",
        encoding="utf-8",
    )
    proc = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}\n{proc.stdout}"
    return proc.stdout


def test_ac7_frontend_xss_is_text_only(tmp_path):
    src = (ROOT / "web/assets/chat/ui-cards.js")
    if src.exists():
        text = src.read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "eval(", "new Function"):
            assert bad not in text
    evil = '<img src=x onerror=alert(1)><script>alert(2)</script>'
    cards = [
        {"type": "stat_group", "title": evil, "items": [{"label": evil, "value": evil}]},
        {"type": "table", "title": evil, "columns": [evil], "rows": [[evil]]},
        {"type": "bar_chart", "title": evil, "items": [{"label": evil, "value": 1}]},
        {"type": "form", "title": evil, "fields": [
            {"name": "f", "label": evil, "type": "text", "placeholder": evil}]},
    ]
    body = f"""
    const cards = {json.dumps(cards, ensure_ascii=False)};
    const root = document.createElement('div');
    const created = renderUiCards(root, cards, () => true);
    if (created.length !== 4) throw new Error('expected 4 roots, got ' + created.length);
    const allowed = new Set(['DIV','SPAN','TABLE','THEAD','TBODY','TR','TH','TD','BUTTON','FORM','LABEL','INPUT','TEXTAREA','SELECT','OPTION']);
    for (const r of created) {{
      for (const n of allNodes(r)) {{
        if (!allowed.has(n.tagName)) throw new Error('unexpected tag ' + n.tagName);
      }}
      if (!r.textContent.includes('<img src=x onerror=alert(1)>')) throw new Error('payload not text');
    }}
    console.log('OK');
    """
    assert "OK" in _run_node(tmp_path, body)


def test_ac8_frontend_four_cards_and_table_sort(tmp_path):
    calls = []
    body = f"""
    let chartOpt = null;
    window.echarts = {{ init(el) {{ return {{ setOption(opt) {{ chartOpt = opt; }}, resize(){{}}, dispose(){{}} }}; }} }};
    const cards = {json.dumps(_valid_cards(), ensure_ascii=False)};
    const root = document.createElement('div');
    const created = renderUiCards(root, cards, () => true);
    if (!created[0].className.includes('ui-card-stat_group')) throw new Error('stat class');
    const stats = allNodes(created[0]).filter(n => n.classList.contains('ui-stat'));
    if (stats.length !== 2) throw new Error('stat count');
    const tableCard = created[1];
    const rowsText = () => allNodes(tableCard).filter(n => n.tagName === 'TR')
      .slice(1).map(tr => tr.children[0].textContent);
    if (rowsText().join(',') !== '研发,市场') throw new Error('initial ' + rowsText());
    const btns = allNodes(tableCard).filter(n => n.classList.contains('ui-th-btn'));
    if (btns.length !== 2) throw new Error('th buttons ' + btns.length);
    const colIdx = cards[1].columns.indexOf('金额');
    btns[colIdx].dispatchEvent({{ type: 'click' }});
    if (rowsText().join(',') !== '市场,研发') throw new Error('asc numeric ' + rowsText());
    btns[colIdx].dispatchEvent({{ type: 'click' }});
    if (rowsText().join(',') !== '研发,市场') throw new Error('desc numeric ' + rowsText());
    const noSort = Object.assign({{}}, cards[1], {{ sortable: false }});
    const nsRoot = document.createElement('div');
    renderUiCards(nsRoot, [noSort], null);
    if (allNodes(nsRoot).filter(n => n.classList.contains('ui-th-btn')).length !== 0) throw new Error('sortable false');
    if (!chartOpt || chartOpt.tooltip.renderMode !== 'richText') throw new Error('richText tooltip');
    if (chartOpt.series[0].type !== 'bar') throw new Error('bar series');
    if (JSON.stringify(chartOpt.xAxis.data) !== JSON.stringify(['1月','2月'])) throw new Error('labels');
    if (JSON.stringify(chartOpt.series[0].data) !== JSON.stringify([12,18])) throw new Error('values');
    if (Object.prototype.hasOwnProperty.call(chartOpt.tooltip, 'formatter')) throw new Error('tooltip formatter');
    if (!root.classList.contains('has-ui-cards')) throw new Error('has-ui-cards width hook missing');
    window.echarts = undefined;
    const fbRoot = document.createElement('div');
    renderUiCards(fbRoot, [cards[2]], null);
    if (!allNodes(fbRoot).some(n => n.classList.contains('ui-chart-fallback'))) throw new Error('fallback missing');
    if (!fbRoot.textContent.includes('1月')) throw new Error('fallback text');
    console.log('OK');
    """
    assert "OK" in _run_node(tmp_path, body)
    assert calls == []


def test_ac9_form_submit_and_main_wiring(tmp_path):
    form_card = _valid_cards()[3]
    body = f"""
    const card = {json.dumps(form_card, ensure_ascii=False)};
    const root = document.createElement('div');
    const sent = [];
    renderUiCards(root, [card], (text) => {{ sent.push(text); return true; }});
    const form = allNodes(root).find(n => n.tagName === 'FORM');
    form.dispatchEvent({{ type: 'submit' }});
    if (sent.length !== 0) throw new Error('required bypassed');
    const sel = allNodes(form).find(n => n.tagName === 'SELECT');
    if (!sel.classList.contains('ui-invalid')) throw new Error('ui-invalid missing');
    sel.value = '';
    form.dispatchEvent({{ type: 'submit' }});
    if (sent.length !== 0) throw new Error('empty required select bypassed');
    sel.value = '研发';
    form.dispatchEvent({{ type: 'submit' }});
    if (sent.length !== 1) throw new Error('submit count ' + sent.length);
    if (!sent[0].includes('「补充查询条件」提交：') || !sent[0].includes('- 部门：研发')) throw new Error(sent[0]);
    const btn = allNodes(form).find(n => n.classList.contains('ui-form-submit'));
    if (!btn.disabled || btn.textContent !== '已提交') throw new Error('btn state');
    """
    _run_node(tmp_path, body)

    main = (ROOT / "web/assets/chat/main.js").read_text(encoding="utf-8")
    assert "./ui-cards.js" in main and "renderUiCards" in main
    assert "ui_card" in main and "m.ui_cards" in main


def test_ac10_vendor_echarts_offline_and_no_cdn():
    vendor = ROOT / "web/vendor/echarts.min.js"
    lic = ROOT / "web/vendor/ECHARTS_LICENSE.txt"
    assert vendor.exists() and vendor.stat().st_size > 500_000
    assert lic.exists() and "Apache License" in lic.read_text(encoding="utf-8")

    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    assert "/vendor/echarts.min.js" in html
    assert "cdn" not in html.lower() or "http" not in html.lower()
    main_js = (ROOT / "web/assets/chat/main.js").read_text(encoding="utf-8")
    js = (ROOT / "web/assets/chat/ui-cards.js").read_text(encoding="utf-8")
    assert "https://" not in js and "http://" not in js
    assert "/vendor/echarts.min.js" in html
    assert main_js and html

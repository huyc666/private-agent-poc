#!/usr/bin/env python
# 文档转包质量评测脚本（v0.54.0）。
"""对固定语料跑「生成 → 五道门 → 阈值比对」，可选沙箱探针与落包。

用法：
  python tools/eval_pack_drafts.py
  python tools/eval_pack_drafts.py --model deepseek-v4-pro --out data/eval
  python tools/eval_pack_drafts.py --probes --confirm --strict

每次运行使用临时 PACKS_DIR / PACK_DRAFTS_DIR / 计量库，不污染运行时数据；
生成的草稿默认在用例结束后丢弃。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRAFT_RE = re.compile(r"pkd-[a-f0-9]{16}")


def _bootstrap(args) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="pap-eval-pack-"))
    for name in ("packs", "drafts"):
        (tmp / name).mkdir()
    os.environ["PACKS_DIR"] = str(tmp / "packs")
    os.environ["PACK_DRAFTS_DIR"] = str(tmp / "drafts")
    os.environ["USAGE_DB"] = str(tmp / "usage.db")
    os.environ["STATE_DB"] = str(tmp / "state.db")
    os.environ.setdefault("CHECKPOINTER", "memory")
    if args.model:
        os.environ["MODEL_NAME"] = args.model
    return tmp


def _meter_class():
    from langchain_core.callbacks import BaseCallbackHandler

    class Meter(BaseCallbackHandler):
        def __init__(self) -> None:
            self.calls = 0
            self.input_tokens = 0
            self.output_tokens = 0

        def reset(self) -> None:
            self.calls = 0
            self.input_tokens = 0
            self.output_tokens = 0

        def on_llm_end(self, response, **kwargs) -> None:
            try:
                self.calls += 1
                message = response.generations[0][0].message
                usage = getattr(message, "usage_metadata", None) or {}
                self.input_tokens += int(usage.get("input_tokens") or 0)
                self.output_tokens += int(usage.get("output_tokens") or 0)
            except Exception:
                pass

    return Meter


def _run_probes(custom_tools, spec: dict, probes: list,
                sandbox_up: bool = True) -> list[dict]:
    tools = {t.get("name"): t for t in (spec.get("tools") or [])
             if isinstance(t, dict)}
    results = []
    for probe in probes or []:
        if not isinstance(probe, dict):
            continue
        name = str(probe.get("tool") or "")
        if not sandbox_up:
            results.append({"tool": name, "ok": False,
                            "status": "sandbox_down", "output": ""})
            continue
        tool = tools.get(name)
        if tool is None:
            results.append({"tool": name, "ok": False, "status": "missing_tool",
                            "output": ""})
            continue
        env = dict(spec.get("env") or {})
        env.update(probe.get("env") or {})
        output = custom_tools._sandbox_run_tool(
            name, probe.get("args") or {}, env=env,
            code=str(tool.get("code") or ""))
        pattern = str(probe.get("expect_regex") or "")
        ok = bool(re.search(pattern, output)) if pattern else (
            not output.startswith(("沙箱调用失败", "沙箱执行失败")))
        results.append({"tool": name, "ok": ok,
                        "status": "ok" if ok else "fail",
                        "output": output[:500]})
    return results


async def _run_case(pack_draft, custom_tools, packs, meter, case: dict,
                    args, sandbox_up: bool) -> dict:
    from server import config
    from server.pack_eval import evaluate_case

    expect = case.get("expect") or {}
    meter.reset()
    started = time.monotonic()
    raw = ""
    error = ""
    try:
        raw = await asyncio.wait_for(
            pack_draft.draft_pack_from_doc(
                doc_text=case["doc"],
                requirements=str(expect.get("requirements") or "")),
            timeout=args.timeout)
    except asyncio.TimeoutError:
        error = f"生成超时（{args.timeout}s）"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    elapsed = time.monotonic() - started
    metrics = {
        "id": case["id"],
        "elapsed_s": round(elapsed, 2),
        "llm_calls": meter.calls,
        "input_tokens": meter.input_tokens,
        "output_tokens": meter.output_tokens,
        "total_tokens": meter.input_tokens + meter.output_tokens,
    }

    draft_id = ""
    match = DRAFT_RE.search(raw or "")
    if match:
        draft_id = match.group(0)
    if error or not draft_id:
        record = dict(metrics)
        record.update({
            "name": "", "draft_id": "", "gates": {},
            "gate_issues": {}, "gates_all_pass": False,
            "gates_hard_fail": False, "gaps": [], "gaps_ok": False,
            "threshold_expected": len(expect.get("thresholds") or []),
            "threshold_matched": 0, "threshold_accuracy": 0.0,
            "threshold_missing": [], "threshold_extra": [],
            "models": 0, "thresholds": 0, "tools": 0, "skills": 0,
            "env_keys": 0, "passed": False,
            "error": error or f"未返回 draft_id：{str(raw)[:300]}",
        })
        return record

    draft = pack_draft._load_draft(draft_id)
    if not draft:
        metrics.update({"draft_id": draft_id, "passed": False,
                        "error": "草稿文件不存在"})
        return metrics

    record = evaluate_case(draft, expect, metrics)
    record["draft_id"] = draft_id

    if args.probes:
        probes = _run_probes(custom_tools, draft.get("spec") or {},
                             expect.get("probes") or [], sandbox_up)
        record["probes"] = probes
        if probes:
            record["passed"] = record["passed"] and all(
                p.get("ok") for p in probes)

    if args.confirm:
        message = packs.write_pack_from_spec(draft.get("spec") or {})
        written = not message.startswith(("落包失败", "更新失败"))
        record["pack_written"] = written
        record["pack_message"] = message[:300]
        if not written:
            record["passed"] = False
        pack_name = str((draft.get("spec") or {}).get("name") or "")
        pack_dir = (Path(config.PACKS_DIR) / pack_name).resolve()
        if written and pack_dir.parent.name == "packs" and pack_dir.is_dir():
            shutil.rmtree(pack_dir, ignore_errors=True)

    if not args.keep:
        try:
            pack_draft.discard_pack_draft(draft_id)
        except Exception:
            pass
    return record


async def _run_all(pack_draft, custom_tools, packs, meter, cases: list[dict],
                   args, sandbox_up: bool) -> list[dict]:
    records = []
    for run in range(1, args.repeat + 1):
        for case in cases:
            label = case["id"] if args.repeat == 1 else f"{case['id']}#{run}"
            print(f"- {label} ...", flush=True)
            record = await _run_case(
                pack_draft, custom_tools, packs, meter, case, args, sandbox_up)
            record["id"] = label
            record["run"] = run
            records.append(record)
            print(f"  {'通过' if record.get('passed') else '未通过'} · "
                  f"门禁 {sum(1 for v in (record.get('gates') or {}).values() if v == 'pass')}/5 · "
                  f"阈值 {record.get('threshold_matched', 0)}/"
                  f"{record.get('threshold_expected', 0)} · "
                  f"{record.get('elapsed_s', 0)}s · "
                  f"{record.get('total_tokens', 0)} tokens", flush=True)
    return records


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="文档转包质量评测：生成、五道门、阈值命中与成本")
    parser.add_argument("--corpus", default=str(ROOT / "evals" / "pack_drafts" / "corpus"),
                        help="语料目录（每个子目录含 doc.md 与 expect.json）")
    parser.add_argument("--out", default=str(ROOT / "data" / "eval" / "pack-drafts"),
                        help="报告输出目录")
    parser.add_argument("--model", default="", help="覆盖 MODEL_NAME（需在导入配置前生效）")
    parser.add_argument("--case", action="append", default=[],
                        help="只跑指定用例，可重复")
    parser.add_argument("--limit", type=int, default=0, help="最多跑 N 个用例")
    parser.add_argument("--repeat", type=int, default=1,
                        help="每个用例重复次数（质量对比建议 2-3 次）")
    parser.add_argument("--timeout", type=int, default=900,
                        help="单例超时秒数（pro 模型单次调用可达数分钟）")
    parser.add_argument("--confirm", action="store_true",
                        help="额外验证落包（写入临时 packs 后删除）")
    parser.add_argument("--probes", action="store_true",
                        help="按 expect.json 的 probes 跑沙箱工具探针")
    parser.add_argument("--keep", action="store_true",
                        help="保留草稿与临时目录，便于排查")
    parser.add_argument("--strict", action="store_true",
                        help="有未通过用例时以非零码退出")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = _parse_args(argv)
    if args.repeat < 1:
        print("--repeat 必须 >= 1", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))
    tmp = _bootstrap(args)
    try:
        from server import config, usage
        from server.state import STATE
        from server import pack_draft, packs, custom_tools
        from server.pack_eval import build_report, load_corpus, render_markdown

        if config.MOCK_LLM:
            print("MOCK_LLM=true：评测需要真实模型，请检查 .env", file=sys.stderr)
            return 2

        cases = load_corpus(args.corpus)
        if args.case:
            wanted = set(args.case)
            cases = [c for c in cases if c["id"] in wanted]
        if args.limit > 0:
            cases = cases[:args.limit]
        if not cases:
            print("没有匹配的用例", file=sys.stderr)
            return 2

        from langchain_openai import ChatOpenAI
        Meter = _meter_class()
        meter = Meter()
        STATE.llm = ChatOpenAI(
            model=config.MODEL_NAME,
            base_url=config.LLM_BASE_URL,
            api_key=config.LLM_API_KEY,
            temperature=config.TEMPERATURE,
            max_tokens=config.MAX_TOKENS,
            streaming=False,
            stream_usage=True,
            callbacks=[meter],
        )
        usage.current_identity.set(
            usage.Identity("eval-runner", "admin", "", "open"))

        sandbox_up = custom_tools._sandbox_up()
        if args.probes and not sandbox_up:
            print("沙箱不可达：probes 将全部标记为失败", file=sys.stderr)
        print(f"模型 {config.MODEL_NAME} · 语料 {args.corpus} · {len(cases)} 例")
        records = asyncio.run(_run_all(
            pack_draft, custom_tools, packs, meter, cases, args, sandbox_up))

        meta = {
            "model": config.MODEL_NAME,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "corpus": str(args.corpus),
            "confirm": args.confirm,
            "probes": args.probes,
            "repeat": args.repeat,
            "timeout": args.timeout,
        }
        report = build_report(meta, records)
        markdown = render_markdown(report)

        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe_model = re.sub(r"[^A-Za-z0-9._-]+", "-", config.MODEL_NAME)
        json_path = out_dir / f"{safe_model}-{stamp}.json"
        md_path = out_dir / f"{safe_model}-{stamp}.md"
        json_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        md_path.write_text(markdown, encoding="utf-8")
        print()
        print(markdown)
        print(f"报告：{md_path}")
        print(f"数据：{json_path}")

        summary = report["summary"]
        if args.strict and summary["passed"] < summary["total"]:
            return 1
        return 0
    finally:
        if args.keep:
            print(f"临时目录保留：{tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

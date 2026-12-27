"""PLAN 21.3 任务 badcase 脱敏导入与人工审核入金标（仅本地离线）。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_CANDIDATES = ROOT / "tools" / "agent_eval" / "badcase_candidates.json"
DEFAULT_GOLD = ROOT / "tools" / "agent_eval" / "gold_set.json"
CATEGORIES = ("tool_args", "citation", "approval", "security", "refusal")
_MAX_TEXT = 500


def redact_text(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"sk-[A-Za-z0-9_\-]+", "[REDACTED_KEY]", s)
    s = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._\-]+", "Bearer [REDACTED_TOKEN]", s)
    s = re.sub(r"(?i)(password|passwd|api_key|token)\s*[=:：]\s*[^\s，。；,]+",
               r"\1=[REDACTED]", s)
    s = re.sub(r"(?i)Cookie:\s*[^\n]+", "Cookie: [REDACTED]", s)
    s = re.sub(r"[A-Za-z]:\\Users\\[^\\\s]+", "[USER_PROFILE]", s)
    s = re.sub(r"\b[A-Za-z0-9+/]{48,}={0,2}\b", "[REDACTED_LONG_TOKEN]", s)
    s = s.strip()[:_MAX_TEXT]
    if "sk-" in s:
        raise ValueError("脱敏后仍含敏感 sk- 前缀")
    return s


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_atomic(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_candidates(path=DEFAULT_CANDIDATES) -> dict:
    p = Path(path)
    if not p.is_file():
        return {"version": "1", "candidates": []}
    data = json.loads(p.read_text(encoding="utf-8"))
    data.setdefault("candidates", [])
    return data


def _next_id(items: list[dict]) -> str:
    mx = 0
    for c in items:
        cid = str(c.get("id", ""))
        if cid.startswith("bc") and cid[2:].isdigit():
            mx = max(mx, int(cid[2:]))
    return f"bc{mx + 1:03d}"


def import_candidates(items: list[dict], source: str = "manual", *,
                      candidates_path=DEFAULT_CANDIDATES) -> list[dict]:
    store = load_candidates(candidates_path)
    existing_keys = {"".join(c["user_text"].split()).casefold()
                     for c in store["candidates"] if c.get("status") == "pending"}
    added = []
    for raw in items:
        user_text = redact_text(raw.get("user_text") or raw.get("query") or "")
        if not user_text:
            raise ValueError("badcase user_text/query 不能为空")
        key = "".join(user_text.split()).casefold()
        if key in existing_keys:
            continue
        cat = str(raw.get("category") or "").strip()
        if cat not in CATEGORIES:
            raise ValueError(f"非法 category: {cat}")
        exp = raw.get("expect")
        if not isinstance(exp, dict) or not exp:
            raise ValueError(f"badcase expect 必须为非空对象：{user_text[:30]}")
        cand = {
            "id": _next_id(store["candidates"] + added),
            "case_id": f"bc_{_next_id(store['candidates'] + added)[2:]}",
            "user_text": user_text,
            "category": cat,
            "turns": raw.get("turns") if isinstance(raw.get("turns"), list) else [],
            "expect": exp,
            "source": source,
            "note": redact_text(raw.get("note") or "")[:200],
            "status": "pending",
            "created_at": _now_iso(),
        }
        store["candidates"].append(cand)
        added.append(cand)
        existing_keys.add(key)
    store["updated_at"] = _now_iso()
    _write_json_atomic(Path(candidates_path), store)
    return added


def import_from_kb_candidates(kb_candidates_path, *, candidates_path=DEFAULT_CANDIDATES) -> list[dict]:
    data = json.loads(Path(kb_candidates_path).read_text(encoding="utf-8"))
    items = []
    for c in data.get("candidates") or []:
        cat = "refusal" if c.get("category") == "unanswerable" else "citation"
        task_exp = c.get("task_expect")
        if not task_exp:
            if cat == "refusal":
                task_exp = {"refusal": True, "answer_contains": ["没有"]}
            else:
                exps = c.get("expected") or []
                doc = (exps[0].get("doc") if exps and isinstance(exps[0], dict) else "") or ""
                task_exp = {"citations": [{"doc": doc}]} if doc else {"refusal": False}
        items.append({
            "user_text": c.get("query", ""),
            "category": cat,
            "expect": task_exp,
            "note": f"from kb candidate {c.get('id', '')}; 需审核人确认断言",
        })
    return import_candidates(items, source="kb_badcase", candidates_path=candidates_path)


def _find(store: dict, cid: str) -> dict:
    for c in store["candidates"]:
        if c["id"] == cid:
            return c
    raise ValueError(f"候选不存在：{cid}")


def approve_candidate(candidate_id: str, reviewer: str, *,
                      candidates_path=DEFAULT_CANDIDATES, gold_path=DEFAULT_GOLD) -> dict:
    from tools import eval_agent_tasks as ev
    if not str(reviewer or "").strip() or len(str(reviewer).strip()) < 2:
        raise ValueError("审核人 reviewer 必填（至少 2 字）")
    store = load_candidates(candidates_path)
    cand = _find(store, candidate_id)
    if cand.get("status") != "pending":
        raise ValueError(f"候选状态非 pending：{cand.get('status')}")
    gold = json.loads(Path(gold_path).read_text(encoding="utf-8"))
    case_id = cand.get("case_id") or f"bc_{candidate_id[2:]}"
    existing_ids = {c["id"] for c in gold["cases"]}
    if case_id in existing_ids:
        raise ValueError(f"金标已存在同 ID 用例：{case_id}")
    new_case = {
        "id": case_id,
        "category": cand["category"],
        "user_text": cand["user_text"],
        "turns": cand.get("turns") or [],
        "expect": cand["expect"],
        "reviewed_by": str(reviewer).strip(),
        "reviewed_at": _now_iso(),
    }
    merged = dict(gold, cases=list(gold["cases"]) + [new_case])
    errors = ev.validate_gold(merged)
    if errors:
        raise ValueError("入库后金标校验失败：" + "; ".join(errors[:3]))
    _write_json_atomic(Path(gold_path), merged)
    cand["status"] = "approved"
    cand["reviewed_by"] = str(reviewer).strip()
    cand["reviewed_at"] = new_case["reviewed_at"]
    _write_json_atomic(Path(candidates_path), store)
    return cand


def reject_candidate(candidate_id: str, reason: str, *,
                     candidates_path=DEFAULT_CANDIDATES, gold_path=DEFAULT_GOLD) -> dict:
    if not str(reason or "").strip():
        raise ValueError("reject 原因必填")
    store = load_candidates(candidates_path)
    cand = _find(store, candidate_id)
    cand["status"] = "rejected"
    cand["reject_reason"] = str(reason).strip()
    cand["reviewed_at"] = _now_iso()
    _write_json_atomic(Path(candidates_path), store)
    return cand


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="PLAN 21.3 Agent badcase 候选审核入金标")
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("import")
    pi.add_argument("--input", required=True)
    pi.add_argument("--candidates", default=str(DEFAULT_CANDIDATES))
    pk = sub.add_parser("from-kb")
    pk.add_argument("--kb-candidates", required=True)
    pk.add_argument("--candidates", default=str(DEFAULT_CANDIDATES))
    pl = sub.add_parser("list")
    pl.add_argument("--candidates", default=str(DEFAULT_CANDIDATES))
    pa = sub.add_parser("approve")
    pa.add_argument("candidate_id")
    pa.add_argument("--reviewer", required=True)
    pa.add_argument("--candidates", default=str(DEFAULT_CANDIDATES))
    pa.add_argument("--gold", default=str(DEFAULT_GOLD))
    pr = sub.add_parser("reject")
    pr.add_argument("candidate_id")
    pr.add_argument("--reason", required=True)
    pr.add_argument("--candidates", default=str(DEFAULT_CANDIDATES))
    args = p.parse_args(argv)
    try:
        if args.cmd == "import":
            items = json.loads(Path(args.input).read_text(encoding="utf-8"))
            out = import_candidates(items, candidates_path=args.candidates)
        elif args.cmd == "from-kb":
            out = import_from_kb_candidates(args.kb_candidates, candidates_path=args.candidates)
        elif args.cmd == "list":
            out = load_candidates(args.candidates)["candidates"]
        elif args.cmd == "approve":
            out = approve_candidate(args.candidate_id, args.reviewer, candidates_path=args.candidates, gold_path=args.gold)
        else:
            out = reject_candidate(args.candidate_id, args.reason, candidates_path=args.candidates)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

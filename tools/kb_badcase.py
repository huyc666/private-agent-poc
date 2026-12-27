#!/usr/bin/env python3
"""检索 badcase 候选金标管理（PLAN 19.6）。

把检索审计中发现的坏案例转成「候选金标」，审核通过后追加进 19.1 的
`tools/kb_eval/gold_set.json`，形成「badcase → 金标 → 评测回归」闭环。

所有写入走原子替换（同目录临时文件 + os.replace），避免半截 JSON。
"""
import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_GOLD = ROOT / "tools" / "kb_eval" / "gold_set.json"
DEFAULT_CANDIDATES = ROOT / "tools" / "kb_eval" / "gold_candidates.json"
DEFAULT_CORPUS = ROOT / "tools" / "kb_eval" / "corpus"
CATEGORIES = ("verbatim", "paraphrase", "cross_term", "distractor", "unanswerable")
_MAX_QUERY = 500


def _exists_corpus(corpus_dir) -> bool:
    return bool(corpus_dir) and Path(corpus_dir).is_dir()


def _norm_query(text: str) -> str:
    return "".join(str(text).split()).casefold()


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json_atomic(path: Path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                               dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_gold(path=DEFAULT_GOLD) -> dict:
    """读取金标集；文件不存在时返回空金标结构。"""
    path = Path(path)
    if not path.is_file():
        return {"version": "0", "corpus_version": "1", "queries": []}
    data = _read_json(path)
    if not isinstance(data, dict):
        raise ValueError("金标文件结构非法")
    data.setdefault("queries", [])
    if not isinstance(data["queries"], list):
        raise ValueError("金标文件结构非法")
    return data


def load_candidates(path=DEFAULT_CANDIDATES) -> dict:
    """读取候选金标；文件不存在时返回空候选结构。"""
    path = Path(path)
    if not path.is_file():
        return {"spec": "19.6", "version": "1", "updated_at": "",
                "candidates": []}
    data = _read_json(path)
    if not isinstance(data, dict):
        raise ValueError("候选文件结构非法")
    data.setdefault("candidates", [])
    if not isinstance(data["candidates"], list):
        raise ValueError("候选文件结构非法")
    return data


def _parse_expected(expected, corpus_dir=None) -> list:
    """把 `doc.md#heading` / `doc.md` / dict 列表归一成 expected 列表。"""
    if expected is None:
        return []
    if isinstance(expected, str):
        items = [expected]
    elif isinstance(expected, (list, tuple)):
        items = list(expected)
    else:
        raise ValueError("expected 必须是字符串或列表")
    out: list = []
    seen = set()
    for item in items:
        if isinstance(item, str):
            raw = item.strip()
            if not raw:
                continue
            if "#" in raw:
                doc, heading = raw.split("#", 1)
                doc, heading = doc.strip(), heading.strip()
            else:
                doc, heading = raw, ""
        elif isinstance(item, dict):
            doc = str(item.get("doc") or "").strip()
            heading = str(item.get("heading") or "").strip()
        else:
            raise ValueError("expected 项格式非法")
        if not doc:
            raise ValueError("expected 缺少文档名")
        if ("/" in doc or "\\" in doc or doc in (".", "..")):
            raise ValueError(f"expected 文档名非法：{doc}")
        entry = {"doc": doc}
        if heading:
            entry["heading"] = heading
        key = (doc, heading)
        if key in seen:
            continue
        seen.add(key)
        out.append(entry)
    if out and _exists_corpus(corpus_dir):
        corpus = Path(corpus_dir)
        for entry in out:
            if not (corpus / entry["doc"]).is_file():
                raise ValueError(f"语料目录中不存在文档：{entry['doc']}")
    return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def add_candidate(query, category, expected=None, *, source="manual", note="",
                  gold_path=DEFAULT_GOLD, candidates_path=DEFAULT_CANDIDATES,
                  corpus_dir=DEFAULT_CORPUS) -> dict:
    """新增一条 pending 候选金标（校验分类/期望/文档存在/重复）。"""
    text = str(query or "").strip()
    if not text:
        raise ValueError("query 不能为空")
    if len(text) > _MAX_QUERY:
        raise ValueError(f"query 不得超过 {_MAX_QUERY} 字")
    cat = str(category or "").strip().lower()
    if cat not in CATEGORIES:
        raise ValueError(f"未知分类：{category}")
    exp = _parse_expected(expected, corpus_dir)
    if not exp and cat != "unanswerable":
        raise ValueError("无期望文档时分类必须为 unanswerable")
    answerable = bool(exp)

    gold = load_gold(gold_path)
    candidates = load_candidates(candidates_path)
    key = _norm_query(text)
    for existing in list(gold.get("queries") or []):
        if isinstance(existing, dict) and _norm_query(existing.get("query", "")) == key:
            raise ValueError("该查询已存在于金标集")
    for existing in list(candidates.get("candidates") or []):
        if isinstance(existing, dict) and _norm_query(existing.get("query", "")) == key:
            raise ValueError("该查询已存在于候选集")

    max_id = 0
    for existing in candidates.get("candidates") or []:
        cid = str(existing.get("id", ""))
        if cid.startswith("c") and cid[1:].isdigit():
            max_id = max(max_id, int(cid[1:]))
    candidate = {
        "id": f"c{max_id + 1:03d}",
        "query": text,
        "category": cat,
        "expected": exp,
        "answerable": answerable,
        "source": source,
        "status": "pending",
        "created_at": _now_iso(),
        "note": str(note or ""),
    }
    candidates.setdefault("candidates", []).append(candidate)
    candidates["updated_at"] = _now_iso()
    _write_json_atomic(candidates_path, candidates)
    return candidate


def add_from_audit(audit_id, category, expected=None, note="", *,
                   gold_path=DEFAULT_GOLD, candidates_path=DEFAULT_CANDIDATES,
                   corpus_dir=DEFAULT_CORPUS) -> dict:
    """从检索审计记录创建候选金标（source = audit:<id>）。"""
    from server import kb_search_audit

    rec = kb_search_audit.get(int(audit_id))
    if not rec:
        raise ValueError(f"检索审计记录不存在：{audit_id}")
    return add_candidate(
        rec.get("query", ""), category, expected,
        source=f"audit:{int(audit_id)}", note=note,
        gold_path=gold_path, candidates_path=candidates_path,
        corpus_dir=corpus_dir)


def _find_candidate(candidates: dict, candidate_id: str) -> dict:
    for item in candidates.get("candidates") or []:
        if isinstance(item, dict) and item.get("id") == candidate_id:
            return item
    raise ValueError(f"候选用例不存在：{candidate_id}")


def approve_candidate(candidate_id, *, reviewer="", gold_path=DEFAULT_GOLD,
                      candidates_path=DEFAULT_CANDIDATES,
                      corpus_dir=DEFAULT_CORPUS) -> dict:
    """审核通过：追加进金标集并递增版本，候选标记 approved。"""
    gold = load_gold(gold_path)
    candidates = load_candidates(candidates_path)
    cand = _find_candidate(candidates, str(candidate_id))
    if cand.get("status") != "pending":
        raise ValueError(f"候选状态不是 pending：{candidate_id}")
    queries = gold.setdefault("queries", [])
    max_id = 0
    for item in queries:
        qid = str(item.get("id", ""))
        if qid.startswith("q") and qid[1:].isdigit():
            max_id = max(max_id, int(qid[1:]))
    new_id = f"q{max_id + 1:03d}"
    entry = {
        "id": new_id,
        "query": cand.get("query", ""),
        "category": cand.get("category", ""),
        "expected": list(cand.get("expected") or []),
        "answerable": bool(cand.get("answerable")),
    }
    queries.append(entry)
    try:
        version = int(str(gold.get("version", "1")))
    except (TypeError, ValueError):
        version = 1
    gold["version"] = str(version + 1)
    gold["updated"] = _now_iso()
    cand["status"] = "approved"
    cand["approved_id"] = new_id
    cand["approved_at"] = _now_iso()
    cand["reviewer"] = str(reviewer or "")
    candidates["updated_at"] = _now_iso()
    _write_json_atomic(gold_path, gold)
    _write_json_atomic(candidates_path, candidates)
    return entry


def reject_candidate(candidate_id, reason="", *, gold_path=DEFAULT_GOLD,
                     candidates_path=DEFAULT_CANDIDATES,
                     corpus_dir=DEFAULT_CORPUS) -> dict:
    """审核拒绝：候选标记 rejected 并记录原因，不改动金标集。"""
    candidates = load_candidates(candidates_path)
    cand = _find_candidate(candidates, str(candidate_id))
    if cand.get("status") != "pending":
        raise ValueError(f"候选状态不是 pending：{candidate_id}")
    cand["status"] = "rejected"
    cand["reason"] = str(reason or "")
    cand["rejected_at"] = _now_iso()
    candidates["updated_at"] = _now_iso()
    _write_json_atomic(candidates_path, candidates)
    return cand


def _cmd_list(args) -> int:
    data = load_candidates(args.candidates)
    for item in data.get("candidates") or []:
        status = item.get("status", "")
        if args.status and status != args.status:
            continue
        print(f"{item.get('id', '')} [{status}] {item.get('category', '')} "
              f"{item.get('query', '')}")
    return 0


def _cmd_add(args) -> int:
    expected = list(args.expected or [])
    cand = add_candidate(
        args.query, args.category, expected, note=args.note,
        gold_path=args.gold, candidates_path=args.candidates,
        corpus_dir=args.corpus)
    print(f"已新增候选 {cand['id']}（pending）")
    return 0


def _cmd_from_audit(args) -> int:
    expected = list(args.expected or [])
    cand = add_from_audit(
        args.audit_id, args.category, expected, note=args.note,
        gold_path=args.gold, candidates_path=args.candidates,
        corpus_dir=args.corpus)
    print(f"已从审计 #{args.audit_id} 新增候选 {cand['id']}（pending）")
    return 0


def _cmd_approve(args) -> int:
    entry = approve_candidate(
        args.candidate_id, reviewer=args.reviewer, gold_path=args.gold,
        candidates_path=args.candidates, corpus_dir=args.corpus)
    print(f"已通过 {args.candidate_id} → 金标 {entry['id']}")
    return 0


def _cmd_reject(args) -> int:
    reject_candidate(
        args.candidate_id, reason=args.reason, gold_path=args.gold,
        candidates_path=args.candidates, corpus_dir=args.corpus)
    print(f"已拒绝 {args.candidate_id}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="检索 badcase 候选金标管理（PLAN 19.6）")
    parser.add_argument("--gold", default=str(DEFAULT_GOLD), help="金标集路径")
    parser.add_argument("--candidates", default=str(DEFAULT_CANDIDATES),
                        help="候选金标路径")
    parser.add_argument("--corpus", default=str(DEFAULT_CORPUS),
                        help="评测语料目录")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出候选")
    p_list.add_argument("--status", default="", help="按状态过滤")
    p_list.set_defaults(func=_cmd_list)

    p_add = sub.add_parser("add", help="手工新增候选")
    p_add.add_argument("--query", required=True)
    p_add.add_argument("--category", required=True)
    p_add.add_argument("--expected", action="append", default=[],
                       help="期望文档（doc.md 或 doc.md#heading，可重复）")
    p_add.add_argument("--note", default="")
    p_add.set_defaults(func=_cmd_add)

    p_audit = sub.add_parser("from-audit", help="从检索审计新增候选")
    p_audit.add_argument("--audit-id", required=True, type=int)
    p_audit.add_argument("--category", required=True)
    p_audit.add_argument("--expected", action="append", default=[])
    p_audit.add_argument("--note", default="")
    p_audit.set_defaults(func=_cmd_from_audit)

    p_ok = sub.add_parser("approve", help="审核通过并追加金标")
    p_ok.add_argument("candidate_id")
    p_ok.add_argument("--reviewer", default="")
    p_ok.set_defaults(func=_cmd_approve)

    p_no = sub.add_parser("reject", help="拒绝候选")
    p_no.add_argument("candidate_id")
    p_no.add_argument("--reason", default="")
    p_no.set_defaults(func=_cmd_reject)
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except Exception as exc:  # noqa: BLE001 - CLI 统一友好报错，不打印堆栈
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

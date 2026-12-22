"""Rerank 质量基准（PLAN 18.3 / v0.87）。

用法：

    python tools/bench_kb_rerank.py --offline --json
    python tools/bench_kb_rerank.py --real --json

`--offline` 完全离线：不加载模型、不发 HTTP，用固定语料与确定性打分函数复现
`baseline` / `rerank` / `degrade` 三组 Hit@3 与 MRR@5；两次运行输出逐字节一致。

`--real` 需要沙箱可达：先 `GET {SANDBOX_URL}/rerank/health`（带
`X-Sandbox-Token`）探活，再 `POST {SANDBOX_URL}/rerank` 精排；仅当部署侧显式
提供宿主可达的 `RERANK_SERVICE_URL` 时才直连其 `/health` 与 `/rerank`。
服务不可用/未就绪直接失败退出，不伪造指标。

本脚本只读，不写任何文件，不改库、不改配置。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(ROOT, "server") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "server"))

import kb_rerank  # noqa: E402

DOCS = [
    # 正确文档：短、聚焦，只出现一次关键信息
    ("annual-leave", "年假天数与申请流程",
     "员工年假按司龄计算：满一年五天，满三年十天，满十年十五天。申请需提前三个工作日提交。"),
    ("sick-leave", "病假与医疗期",
     "病假需提供二级以上医院证明，三天以内主管审批，超过三天需人事复核。"),
    ("expense", "差旅报销标准",
     "差旅报销需在出差结束后十个工作日内提交，附发票与行程单。"),
    ("procurement", "采购比价规则",
     "单笔采购超过五万元须三家比价，超过二十万元须招标。"),
    ("security", "信息安全红线",
     "禁止将客户数据外发至个人邮箱或公有网盘，导出须审批并脱敏。"),
    ("onboarding", "新员工入职",
     "入职首日完成账号开通与安全培训，试用期六个月，配一名导师。"),
    ("reception", "商务接待标准",
     "商务接待须提前报备，人均标准不超过三百元，陪同人数不超过来访人数。"),
    ("overtime", "加班与调休",
     "加班需提前申请并审批，工作日加班可申请调休，调休需在三个月内使用。"),
    # 干扰文档：长文，反复堆砌查询词面但不给答案（模拟关键词堆砌的通用手册）
    ("handbook", "员工手册总则（节选）",
     "本手册适用于全体员工。年假、病假、出差、报销、采购、接待、加班、调休、客户数据、"
     "试用期等各类事项，均应按公司制度办理。年假年假年假，病假病假病假，出差出差出差，"
     "报销报销报销，采购采购采购，接待接待接待，加班加班加班，调休调休调休，客户数据客户数据，"
     "试用期试用期。具体标准以各专项制度为准，本文不重复条款，如有疑问请咨询人力资源部。"
     "本手册将根据经营情况适时修订，最终解释权归公司所有。"),
    ("faq", "人事行政常见问题汇总",
     "问：年假有几天，怎么申请？问：病假需要什么证明？问：出差报销多久内提交？"
     "问：采购多少钱需要招标？问：可以把客户数据发到个人邮箱吗？问：新员工试用期多久？"
     "问：商务接待人均标准？问：加班能不能调休？以上问题请参见对应专项制度，本文仅作索引，"
     "不构成对具体标准的规定。年假、病假、出差、报销、采购、接待、加班、调休、客户数据、试用期，"
     "均以现行制度为准，请勿据此执行。"),
    ("policy-index", "制度文件索引",
     "公司制度分为人事类、财务类、行政类、信息类。人事类含年假、病假、加班、调休、入职、转正；"
     "财务类含报销、采购、付款；行政类含接待、用车、办公用品；信息类含数据分级、客户数据外发审批。"
     "本文仅列目录与责任部门，不重复具体条款。年假、病假、出差、报销、采购、接待、加班、调休、"
     "客户数据、试用期等关键词仅供检索定位使用。"),
    ("training", "合规培训材料",
     "本次培训覆盖信息安全、客户数据外发、采购合规、费用报销、商务接待、劳动纪律等主题。"
     "培训中提到的年假、病假、出差、报销、采购、接待、加班、调休、客户数据、试用期等事项，"
     "均以公司现行制度为准，培训材料不作为执行依据。年假年假，病假病假，出差出差，报销报销。"),
]

QUERIES = [
    ("年假有几天，怎么申请", "annual-leave"),
    ("病假需要什么证明", "sick-leave"),
    ("出差报销多久内提交", "expense"),
    ("采购多少钱需要招标", "procurement"),
    ("可以把客户数据发到个人邮箱吗", "security"),
    ("新员工试用期多久", "onboarding"),
    ("商务接待人均标准", "reception"),
    ("加班能不能调休", "overtime"),
]

_SPLIT = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")


def _tokens(text: str) -> list[str]:
    out: list[str] = []
    for part in _SPLIT.split(text or ""):
        if not part:
            continue
        if part.isascii():
            out.append(part.lower())
            continue
        out.extend(part[i:i + 2] for i in range(max(1, len(part) - 1)))
    return out


def _baseline_score(query: str, text: str) -> float:
    qt = _tokens(query)
    dt = _tokens(text)
    if not qt or not dt:
        return 0.0
    bag = {}
    for t in dt:
        bag[t] = bag.get(t, 0) + 1
    return float(sum(bag.get(t, 0) for t in qt))


def _cross_score(query: str, text: str) -> float:
    qt = _tokens(query)
    dt = set(_tokens(text))
    if not qt or not dt:
        return 0.0
    hits = sum(1 for t in qt if t in dt)
    coverage = hits / float(len(qt))
    density = hits / float(max(1, len(dt)))
    return round(coverage * 0.8 + density * 0.2, 6)


def _rank(query: str, scorer) -> list[str]:
    scored = [(scorer(query, title + "\n" + body), i, doc_id)
              for i, (doc_id, title, body) in enumerate(DOCS)]
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [doc_id for _, _, doc_id in scored]


def _metrics(ranking_fn) -> dict:
    hits = 0
    mrr = 0.0
    for query, expect in QUERIES:
        order = ranking_fn(query)
        top3 = order[:3]
        if expect in top3:
            hits += 1
        if expect in order[:5]:
            mrr += 1.0 / (order.index(expect) + 1)
    n = float(len(QUERIES))
    return {"hit_at_3": round(hits / n, 6), "mrr_at_5": round(mrr / n, 6)}


def _entries_for(query: str) -> list[dict]:
    """按 RRF 基线顺序构造候选条目（doc/content/rank，与生产槽位同义）。"""
    by_id = {doc_id: title + "\n" + body for doc_id, title, body in DOCS}
    return [{"doc": doc_id, "content": by_id[doc_id], "rank": index}
            for index, doc_id in enumerate(_rank(query, _baseline_score), 1)]


def _shared_order(query: str, transport) -> list[str]:
    """经共享 kb_rerank.rerank 排序（注入确定性 transport），保证与生产同一退化语义。"""
    ordered, _ok, _err = kb_rerank.rerank(
        query, _entries_for(query), lambda entry: entry["content"],
        transport, top_k=len(DOCS))
    return [entry["doc"] for entry in ordered]


def _transport_cross(query: str, documents: list[str]):
    return [_cross_score(query, doc) for doc in documents], None


def _transport_fail(query: str, documents: list[str]):
    return None, "service_unavailable"


def run_offline() -> dict:
    baseline_orders = {q: _rank(q, _baseline_score) for q, _ in QUERIES}
    rerank_orders = {q: _shared_order(q, _transport_cross) for q, _ in QUERIES}
    degrade_orders = {q: _shared_order(q, _transport_fail) for q, _ in QUERIES}
    for q, _ in QUERIES:
        if degrade_orders[q] != baseline_orders[q]:
            raise SystemExit("degrade 顺序与 baseline 不一致：" + q)
    return {
        "mode": "offline",
        "version": "v0.87",
        "command": "python tools/bench_kb_rerank.py --offline --json",
        "scorer": "kb_rerank.rerank + 确定性离线 transport（_cross_score）",
        "corpus": {"queries": len(QUERIES), "docs": len(DOCS)},
        "baseline": _metrics(lambda q: baseline_orders[q]),
        "rerank": _metrics(lambda q: rerank_orders[q]),
        "degrade": _metrics(lambda q: degrade_orders[q]),
        "orders": {"baseline": baseline_orders, "rerank": rerank_orders,
                   "degrade": degrade_orders},
        "notes": "baseline=RRF 基线（词袋）；rerank=经共享 kb_rerank.rerank 注入确定性精排分；degrade=注入 service_unavailable 后整批回退，顺序与 baseline 逐条一致",
    }


def _base_url() -> str:
    return (kb_rerank.base_url() or "").rstrip("/")


def _post_json(url: str, payload: dict, timeout: float, token: str = "") -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("X-Sandbox-Token", token)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_json(url: str, timeout: float, token: str = "") -> dict:
    req = urllib.request.Request(url, method="GET")
    if token:
        req.add_header("X-Sandbox-Token", token)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _service() -> tuple[str, str]:
    """返回 (base_url, token)。优先沙箱代理，其次显式 RERANK_SERVICE_URL。"""
    sandbox = (os.environ.get("SANDBOX_URL") or "").strip().rstrip("/")
    if sandbox:
        return sandbox, os.environ.get("SANDBOX_AUTH_TOKEN", "")
    explicit = (os.environ.get("RERANK_SERVICE_URL") or "").strip().rstrip("/")
    if explicit:
        return explicit, ""
    raise SystemExit("--real 需要 SANDBOX_URL（经代理）或显式 RERANK_SERVICE_URL")


def run_real() -> dict:
    base, token = _service()
    try:
        health = _get_json(base + "/rerank/health", kb_rerank.probe_timeout(), token)
    except (urllib.error.URLError, OSError) as exc:
        raise SystemExit(f"精排服务探活失败：{type(exc).__name__}")
    if not health.get("ready"):
        raise SystemExit(f"精排服务未就绪：{health.get('error') or health}")

    def ranking(query: str) -> list[str]:
        order = _rank(query, _baseline_score)
        docs = []
        index = {}
        for pos, doc_id in enumerate(order):
            index[doc_id] = pos
            for d_id, title, body in DOCS:
                if d_id == doc_id:
                    docs.append(title + "\n" + body)
                    break
        data = _post_json(base + "/rerank", {"query": query, "documents": docs},
                          kb_rerank.timeout(), token)
        scores = data.get("scores") or []
        if len(scores) != len(docs):
            raise SystemExit("精排服务返回的分数数量与文档数不符")
        paired = sorted(((float(s), index[d]) for s, d in zip(scores, order)),
                        key=lambda x: (-x[0], x[1]))
        return [order[i] for _, i in paired]

    baseline = _metrics(lambda q: _rank(q, _baseline_score))
    rerank = _metrics(ranking)
    return {
        "mode": "real",
        "version": "v0.87",
        "corpus": {"queries": len(QUERIES), "docs": len(DOCS)},
        "baseline": baseline,
        "rerank": rerank,
        "degrade": baseline,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rerank 质量基准（v0.87）")
    ap.add_argument("--offline", action="store_true", help="离线确定性模式")
    ap.add_argument("--real", action="store_true", help="调用真实精排服务")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出（最后一行）")
    args = ap.parse_args(argv)
    if args.offline == args.real:
        ap.error("必须且只能指定 --offline 或 --real 之一")
    data = run_offline() if args.offline else run_real()
    if args.json:
        # ensure_ascii=True：Windows 控制台默认 GBK，中文直接输出会 UnicodeEncodeError
        print(json.dumps(data, ensure_ascii=True, sort_keys=True))
    else:
        for key in ("baseline", "rerank", "degrade"):
            m = data[key]
            print(f"{key:8s} Hit@3={m['hit_at_3']:.3f} MRR@5={m['mrr_at_5']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

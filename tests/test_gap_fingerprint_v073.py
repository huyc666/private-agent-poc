"""v0.73 / PLAN 10.5：缺口 ID 指纹由 sha1 改为 sha256 截断。

AC1：ID = gap- + sha256(kind|text)[:10]，长度 14；
AC2：同文本稳定、去重后稳定、异文本不同；
AC3：server/ 源码不再出现 sha1；
AC4：确认流程语义不变（新 ID 可确认，旧 sha1 ID 视为未确认且不报错）。
"""
import hashlib
from pathlib import Path

from server import pack_draft


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"

TEXTS = [
    "文档存在未量化标准：处置时限由各单位自行掌握",
    "文档未给出阈值：余额覆盖率预警线",
    "文档含百分比标准：抽查比例不低于 10%",
    "source_quote 未命中：原文未出现该句",
    "其他：来源不明",
]

BLOCKING_TEXTS = [
    "未保留既有规则模型：原 m1 的三条阈值",
    "工具代码语法错误：t1 第 3 行",
    "G2 溯源未通过：阈值无原文依据",
]


def _expected_id(text: str) -> str:
    kind, _, _ = pack_draft._classify_gap(text)
    digest = hashlib.sha256(f"{kind}|{text}".encode("utf-8")).hexdigest()[:10]
    return f"gap-{digest}"


def test_ac1_gap_id_uses_sha256_truncated():
    for text in TEXTS + BLOCKING_TEXTS:
        item = pack_draft._make_gap_item(text)
        assert item["id"] == _expected_id(text)
        assert item["id"].startswith("gap-")
        assert len(item["id"]) == 14
        assert item["text"] == text


def test_ac2_gap_id_stable_and_distinct():
    first = pack_draft._make_gap_item(TEXTS[0])
    again = pack_draft._make_gap_item(TEXTS[0])
    assert first["id"] == again["id"]

    items = pack_draft._gap_items_from_texts(TEXTS + TEXTS[:2])
    assert [i["text"] for i in items] == TEXTS
    ids = [i["id"] for i in items]
    assert ids == [_expected_id(t) for t in TEXTS]
    assert len(set(ids)) == len(ids)

    draft = {"gaps": list(TEXTS)}
    assert [i["id"] for i in pack_draft._ensure_gap_items(draft)] == ids
    assert draft["gap_items"][0]["id"] == ids[0]


def test_ac3_no_sha1_in_server_source():
    offenders = []
    for path in SERVER.rglob("*.py"):
        for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1):
            if "sha1(" in line.lower():
                offenders.append(f"{path.relative_to(ROOT)}:{lineno}")
    assert offenders == []


def test_ac4_confirmation_accepts_new_ids():
    draft = {"gaps": list(TEXTS)}
    state = pack_draft.confirmation_state(draft)
    assert state["blocking_gaps"] == []
    assert len(state["advisory_gaps"]) == len(TEXTS)
    ack = [i["id"] for i in state["advisory_gaps"]]
    assert all(i.startswith("gap-") for i in ack)
    assert pack_draft._confirmation_error(state, ack, "已与业务确认") == ""
    assert state["can_confirm"] is False  # 尚未写入 gap_ack

    pack_draft._store_gap_ack(draft, ack, "已与业务确认", "alice")
    assert draft["gap_ack"]["ids"] == sorted(ack)
    assert pack_draft.confirmation_state(draft)["can_confirm"] is True


def test_ac4_legacy_sha1_ids_treated_as_unacknowledged():
    draft = {"gaps": list(TEXTS)}
    legacy = [
        "gap-" + hashlib.sha1(
            f"{pack_draft._classify_gap(t)[0]}|{t}".encode("utf-8")
        ).hexdigest()[:10]
        for t in TEXTS
    ]
    draft["gap_ack"] = {"ids": legacy, "reason": "旧记录",
                        "by": "bob", "ts": 1.0}
    state = pack_draft.confirmation_state(draft)
    assert len(state["unacknowledged_gaps"]) == len(TEXTS)
    assert state["can_confirm"] is False
    assert "逐项勾选" in pack_draft._confirmation_error(state, [], "")

    pack_draft._store_gap_ack(draft, legacy, "旧记录", "bob")
    assert draft["gap_ack"]["ids"] == []

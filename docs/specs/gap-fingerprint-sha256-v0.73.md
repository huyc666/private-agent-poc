# Spec — 缺口 ID 指纹改用 sha256（v0.73）

> 状态：**已验收**（2026-12-15）。来源：`docs/PLAN.md` 10.5、
> `docs/reviews/2026-12-14-comprehensive-review.md`。
> 前置：v0.72 pack_draft 拆包已完成（原 `server/pack_draft.py` 已迁至
> `server/pack_draft/gaps.py`）。

## 1. 背景与问题

包草稿的结构化缺口项 `gap_items[].id` 由 `gap-` + `sha1(kind|text)[:10]`
生成，用于控制台逐项勾选与 `gap_ack` 审批记录。综合审核（v0.68 基线）把
sha1 列为「低风险但不应继续新增」的遗留用法：此处并非安全指纹，但同一
仓库其他地方已统一 sha256，混用会让静态扫描与人工评审反复追问。

## 2. 目标与非目标

### 2.1 目标

- 缺口 ID 的摘要算法改为 sha256，仍截断为 10 个十六进制字符，保持
  `gap-xxxxxxxxxx` 格式（14 字符）。
- 在代码注释与 spec 中明确：该值只用于「同一缺口跨次加载保持稳定」的
  标识，不承担防篡改或身份校验职责。
- 更新 PLAN 条目中的文件引用（拆包后位置已迁移）。

### 2.2 非目标

- 不改 `gap_items` 其余字段、分类规则、阻断/提示判定与确认流程。
- 不为历史草稿做 ID 回填或迁移。
- 不改包签名、包内容 sha256、草稿 `source.sha256` 等既有安全校验。

## 3. 关键决策

| ID | 决策 | 理由 |
|---|---|---|
| D1 | 摘要改为 `sha256(kind|text)` 截断前 10 位 | 与仓库其他指纹一致；10 位足以在单个草稿的少量缺口内避免碰撞 |
| D2 | 保持 `gap-` 前缀与长度不变 | 控制台按 `data-gap-id` 回传、`gap_ack.ids` 落盘格式不变，无前端/接口改动 |
| D3 | 不做历史 ID 迁移 | 旧 ID 只存在于已确认/已放弃草稿的审计记录中；仅 pending 草稿参与确认，而 pending 草稿的 `gap_items` 每次读取都会重算 |
| D4 | 注释写明「非安全用途」 | 避免后续评审误判为安全指纹，也避免有人据此做校验 |

## 4. 验收标准

- **AC1**：`_make_gap_item(text)["id"]` 等于
  `"gap-" + sha256(f"{kind}|{text}").hexdigest()[:10]`，长度 14。
- **AC2**：同一文本多次构造得到同一 ID；`_gap_items_from_texts` 去重后
  ID 稳定；不同文本得到不同 ID。
- **AC3**：`server/` 源码中不再出现 `sha1`。
- **AC4**：确认流程语义不变——新算法 ID 可正常勾选并写入 `gap_ack`；
  带旧算法 ID 的 `gap_ack` 不会导致异常，只按「未确认」重新要求勾选。
- **AC5**：既有 pack_draft 相关测试（草稿生成、编辑、确认、控制台）全部通过。

## 5. 影响面

- 修改：`server/pack_draft/gaps.py`、`docs/specs/pack-draft-v0.58.0.md`、
  `docs/PLAN.md`、README、`docs/HANDOFF.md`。
- 新增：`tests/test_gap_fingerprint_v073.py`、本 spec。
- 不涉及数据库结构、HTTP 接口、前端与配置项变更。

## 6. 验证记录

- 红基线：新增用例在改动前运行 → **2 failed / 3 passed**（ID 仍为 sha1
  摘要、源码仍含 `sha1`）。
- 实现后：`python -m pytest -q tests/test_gap_fingerprint_v073.py` →
  **5 passed**。
- 定向回归：`tests/test_pack_draft.py tests/test_pack_modules_v072.py
  tests/test_gap_fingerprint_v073.py` → **103 passed**（5.89s）。
- 扩展回归（含草稿确认 API 与控制台 UI）：再加
  `tests/test_workflow_draft_confirm_api.py tests/test_console_ui.py`
  → **178 passed**（10.85s）。
- 全量回归：`python -m pytest -q` → **2249 passed, 32 skipped, 7 warnings
  in 661.09s**（基线 2244 + 新增 5 用例）。

## 7. 已知边界

- 已确认/已放弃草稿中 `gap_ack.ids` 可能仍是旧 sha1 摘要；这些草稿不再
  参与确认，字段仅作审计留痕，读取时不会被校验，也不会被改写。
- 10 位十六进制（40 bit）在单草稿数十个缺口规模下碰撞概率可忽略；即便
  碰撞，也只影响勾选粒度，不涉及权限或完整性。

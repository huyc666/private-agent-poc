# Spec — 包生命周期补全：审批续跑留痕 / 失败重试 / 控制台安装签名删除（v0.36.0）

状态：**已实现（v1.2，实现 + 自动测试 + 全量回归已完成；人工验收完成 3/5，剩两项受本机容器引擎故障阻塞）**
目标版本：v0.36.0（基线 v0.35.0）
流程档位：生产化加固（规模 M，无 PLAN 序号）
出处：用户指示（m09885）「先回到一期刻意不做的几个工作，目的的补全包的基础功能，不然实现领域包的时候功能不全」

## 1. 背景与目标

### 1.1 现状核实（v0.35.0）

v0.35.0 把审批从「同步等待」改成「挂起即返回 + 后台 resume」，领域包的创建、启用、
停用、签名、删除、市场安装六条链路在**对话内**都已闭环。但控制台侧仍有三处断点，
加上一处刻意留白，导致「做一个领域包」的全流程还得靠人记命令：

| 环节 | 现状 | 问题 |
| --- | --- | --- |
| 续跑再遇审批 | `server/approval_worker.py` `resume_once()` 收到 `approval_pending` 直接 `break` | 新审批单已生成但**没有任何提示**：会话里没有说明、没有通知、没有审计。用户以为操作做完了 |
| 执行失败 | `resume_state='failed'` + 审计 + 通知，但只能重新发起 | 一次网络抖动就要从头再走一遍（重新创建包/重新装包），没有「重试」入口 |
| 市场安装 | `#view-market` 只有「下载」；页头写「下载 zip 后由 Agent 安装」 | 管理员必须切到对话页说「装一下 kb-demo」才能装包，控制台无法闭环 |
| 包签名 / 删除 | `#view-packs` 只有启用/停用 | 包市场装进来的包若需签名、装错要删，都只能回对话页 |
| Mock 演示超时 | `MOCK_APPROVAL_WAIT = 120.0`，文案「审批超时（120 秒未响应）」 | 与生产语义（挂起即返回、7 天有效）不一致，演示时容易被误读为产品缺陷 |

### 1.2 与目标的差距

| 能力 | 现状 | 目标 |
| --- | --- | --- |
| 二次挂起可见性 | 静默 break | 会话留说明 + 站内通知 + 审计「审批续跑再次挂起」 |
| 失败重试 | 无 | `POST /api/approvals/{aid}/retry`（admin/approver），重置 `resume_state` 并入队 |
| 控制台装包 | 只能下载 | `POST /api/admin/pack-market/install` + 市场页「安装」按钮 |
| 控制台签名/删包 | 无 | `POST /api/admin/packs/{name}/sign` 与 `/delete` + 包页按钮 |
| Mock 文案 | 「审批超时（120 秒未响应）」 | 点明「演示模式同步等待」，并说明生产为后台续跑 |

### 1.3 非目标（明确不做）

- **不做自动重试**：`resume_state='failed'` 永不自动重排。后台 resume 可能已产生副作用
  （半途写文件、半途调外部 API），自动重放不安全。重试是**人**的决定，且必须留审计。
- **不做控制台发起审批**：装包/签名/删包走 `_admin_guard` 的管理端点，人已在控制台做了
  显式确认（含 `confirm()` 二次确认），与既有 enable/disable 同口径。若改走图内
  `interrupt`，控制台没有会话上下文，会出现「点了安装，审批却挂在看不见的会话里」的怪流程。
- **不改 Mock 的同步等待模型**：Mock 剧本是执行体而不是 LangGraph 图，后台 worker 无从
  resume 它。Mock 只改文案，不改机制。
- **不做审批结果的实时推送**：控制台仍靠手动刷新/切页签拉取。
- **不做包的依赖自动安装**：`requires_modules` 语义不变（7.4 只做沙箱镜像构建）。

## 2. 总体设计

### 2.1 流向

```
审批通过（POST /api/approve）
  └─ approval_worker.wake()
       └─ resume_once(aid)
            ├─ claim_for_resume 抢占
            ├─ stream_reply(resume_aid=aid)
            │    ├─ 正常完成 → mark_resume_done + 通知 approval_done:<tool>
            │    ├─ error → mark_resume_failed + 通知 approval_failed:<tool>:<err>
            │    └─ approval_pending（二次挂起）          ← 本期补齐
            │         ├─ 会话落 assistant 说明文本
            │         ├─ 通知 approval_resumed_pending:<tool>:<new_aid>
            │         └─ 审计「审批续跑再次挂起」
            └─ 返回 "done"

执行失败（resume_state='failed'）
  └─ 控制台「审批」页「重试」按钮
       └─ POST /api/approvals/{aid}/retry
            ├─ 403 非 admin/approver
            ├─ 404 记录不是 failed 态
            └─ requeue_failed(aid) → resume_state=NULL, resumed_at=NULL
                 └─ 审计「审批执行重试」+ approval_worker.wake()

控制台装包
  └─ 包市场页「安装」按钮 → confirm()
       └─ POST /api/admin/pack-market/install {name, version}
            └─ pack_market.execute_install_sync(name, version)
                 ├─ 失败 → 400 {"ok": false, "message": <中文拒绝文案>}
                 └─ 成功 → packs.invalidate_scan_cache()
                          + agent.maybe_reload_custom_tools()
                          + 审计「包市场安装」
```

### 2.2 二次挂起留痕（`server/approval_worker.py`）

`resume_once()` 事件循环里新增 `pending_aid` / `pending_tool` 两个局部变量：

```python
elif kind == "approval_pending":
    pending_aid = str(ev.get("approval_id") or "")
    pending_tool = str(ev.get("tool") or tool)
    break
```

落库分支改为三路（顺序：error → pending → 正常文本）。pending 分支：

- `sessions.append_fenced(...)` 写一条 assistant 说明：
  「⏸ 上一轮操作已完成，但在下一步又遇到需要审批的动作（`<tool>`），已挂起等待处理。
  新审批单 `<aid>` 已在「记录 → 审批」中，处理后会继续执行。」
- `audit.log("system", "system", "审批续跑再次挂起", aid, f"新审批 {pending_aid}")`
- `_notify(session_id, owner, f"approval_resumed_pending:{tool}:{pending_aid}")`
- 仍然 `mark_resume_done(aid)`，返回 `"done"`

要点：

- 返回码仍为 `"done"`——本轮确实执行完了，只是结果里带了「还要再批一次」。
  `tests/test_approval_worker.py::test_second_approval_in_resume_does_not_fail` 语义不变。
- `mark_resume_done` 必须在 pending 分支也调用，否则记录永远停在 `resuming`，
  `reset_stale_resuming` 会把它误判成悬挂。
- `append_fenced` 失败（会话已删）不升级为 failed：新审批单已落库，历史会话丢了不影响它。

### 2.3 失败重试（`server/approval.py` + `server/routes/approvals.py`）

新增：

```python
def requeue_failed(aid: str) -> bool:
    """把「后台执行失败」的审批重新放回待执行队列（人工重试）。

    只允许 failed → 待执行，绝不自动调用。必须同时清 resumed_at：
    reset_stale_resuming 以认领时刻判定悬挂，残留旧值会让新认领立刻被判失败。
    """
    n = _execute(
        "UPDATE approvals SET resume_state = NULL, resumed_at = NULL"
        " WHERE aid = ? AND status = 'approved' AND resume_state = 'failed'",
        (aid,))
    return n > 0
```

端点 `POST /api/approvals/{aid}/retry`（`server/routes/approvals.py`，需补 `import asyncio`）：

- `u = request.state.user or {"username": "", "role": "admin"}`（开放模式同 `/api/approve`）
- 角色不是 `admin`/`approver` → 403 `{"ok": false, "error": "forbidden"}`
- `await asyncio.to_thread(approval.requeue_failed, aid)` 为假 → 404 `{"ok": false, "error": "not_retryable"}`
- 成功 → `audit.log(..., "审批执行重试", target=aid)` + `approval_worker.wake()` + `{"ok": true}`

### 2.4 控制台安装 / 签名 / 删除（`server/webdeps.py` + `server/routes/admin_users.py`）

请求模型：

```python
class PackInstallRequest(BaseModel):
    """包市场安装（v0.36.0）。version 留空取索引里最高版本。"""
    name: str
    version: str = ""
```

三个端点，全部 `_admin_guard` 前置，只在成功时 `_audit`：

| 端点 | 执行 | 失败 | 成功 |
| --- | --- | --- | --- |
| `POST /api/admin/pack-market/install` | `pack_market.execute_install_sync(name, version)` | 400 `{"ok": false, "message": text}` | 200 `{"ok": true, "message": text}` + 清扫描缓存 + 重绑图 + 审计「包市场安装」 |
| `POST /api/admin/packs/{name}/sign` | `packs.sign_pack(name)` | 文案含「失败」→ 400 | 200 + 审计「包签名」 |
| `POST /api/admin/packs/{name}/delete` | `packs.delete_pack(name)` | 含「不存在」→ 404；含「失败」→ 400 | 200 + 审计「删除包」 |

`execute_install_sync` 任何一步失败都返回中文拒绝文案而非抛异常（fail-closed 不落盘），
因此端点用「文案判定」而不是异常判定；「成功」的判据是返回值以 `安装成功` 开头。

### 2.5 前端（`web/console.html`）

**审批页**：表头「操作」前插入「执行」列；`resume_state` 映射
`resuming`→后台执行中 / `done`→执行完成 / `failed`→执行失败 / 空→`—`。
`status==='approved' && resume_state==='failed'` 时操作列给「重试」按钮
（`confirm()` 提示「重试会重新执行该操作，可能重复产生副作用」），
`POST /api/approvals/{aid}/retry`。

**包市场页**：页头文案改为「可由管理员在此直接安装（写入 packs/ 并热加载），
或下载 zip 后交给 Agent」；表头「下载」→「操作」；非 mismatch 条目给「下载」+「安装」。
安装前 `confirm()`：「安装会把包代码写入 packs/ 并立即可被模型调用」。

**包管理页**：非平台包的操作列补「签名」「删除」。删除 `confirm()` 点明
「包目录会被整个删除，无法恢复」；签名在未配 `PACK_SIGNING_KEY` 时后端返回说明文案，前端原样 toast。

### 2.6 Mock 演示文案（`server/mock.py`）

四处超时文案统一为：

```
⏱ 演示模式同步等待 120 秒未收到决议，<动作>已自动取消，未写入任何文件。
   （生产环境为「挂起即返回 + 后台续跑」，不受此窗口限制）
```

四处动作分别为：领域包创建 / 技能创建 / 工具创建 / 删除「{filename}」。
机制不变（仍同步等待），只改文案。

## 3. 测试与验收

### 3.1 自动测试

新增 `tests/test_pack_lifecycle.py`：

1. `requeue_failed` 只对 `approved + failed` 生效；成功清空 `resume_state` 与 `resumed_at`。
2. `requeue_failed` 对 `pending` / `rejected` / `resuming` / `done` 一律返回 False。
3. 重试端点：非 admin/approver → 403；记录不是 failed → 404；成功后审计「审批执行重试」。
4. 安装端点：非 admin → 403；索引里没有该包 → 400 且 `ok=false`；成功路径 monkeypatch
   `execute_install_sync` 返回「安装成功 …」→ 200 且 `agent.maybe_reload_custom_tools` 被调用。
5. 签名端点：`packs.sign_pack` 返回「签名失败…」→ 400；返回成功文案 → 200。
6. 删除端点：返回「领域包「x」不存在」→ 404；返回「删除失败：非法包名」→ 400；成功 → 200。

同步 `tests/test_approval_worker.py`：

- `test_second_approval_in_resume_does_not_fail` 增加断言：会话里落了含「已挂起等待处理」的
  assistant 消息、`notifications` 里出现 `approval_resumed_pending:` 前缀、审计里出现
  「审批续跑再次挂起」。

同步 `tests/test_console_ui.py`：

- 新增 `test_v036_console_pack_lifecycle_is_wired`：断言 `/api/admin/pack-market/install`、
  `/api/approvals/`、`/retry`、`/sign`、`/delete` 出现在源码里；`renderPacks` / `renderMarket` /
  `renderApprovals` 仍存在；`RESUME_TEXT` 映射存在。

### 3.2 人工验收

1. 控制台「包市场」→ 点「安装」→ confirm → 提示「安装成功 …」，切到「包管理」看到新包。
2. 「包管理」→ 对刚装的包点「签名」→ 未配密钥时提示开放模式说明；配置 `PACK_SIGNING_KEY`
   重启后再点 → 提示已签名，信任级别变 `signed`。
3. 「包管理」→ 点「删除」→ confirm → 包消失，对话里让模型列包不再出现。
4. 制造一次续跑失败（如临时把 `APPROVAL_RESUME_TIMEOUT` 调到 1 秒后批准一个慢操作）→
   「审批」页该行「执行」列显示「执行失败」→ 点「重试」→ 变「执行完成」，结果写回会话。
5. 触发二次挂起（让模型连续做两个需审批的动作）→ 会话里出现「已挂起等待处理」说明，
   右上角记录里能看到新审批单。

### 3.3 回归

全量 `python -m pytest -q` → **1517 passed, 28 skipped, 4 warnings in 786.62s**
（基线 1497，+20：`tests/test_pack_lifecycle.py` 18 例 + `tests/test_console_ui.py` 1 例
+ `tests/test_agent_llm.py` 1 例；`tests/test_approval_worker.py` 为既有用例加断言）。

人工验收（真实模型 + 控制台）已完成：市场安装、签名端点、删除包、重试端点四态
（403 / 404 not_retryable）、重试成功链路（failed → retry → done + 结果写回会话）、审计链路。

补充验收（Kiri 恢复后补做）：

- **二次挂起留痕**：`ui-check-admin` 在会话 `eed4898f998a834b` 要求「先删除
  `outputs/_accept_probe.txt`，再创建 probe-skill-2 技能」。首轮返回 `approval_pending`，
  审批单 `6b1ef30617bf`（`delete_workspace_file`）；`dept_manager` 批准后约 4 秒内
  `resuming → done`，同会话出现新审批单 `76611344d869`（`create_skill`）与说明「已挂起等待处理」，
  通知 `approval_resumed_pending:create_skill:76611344d869` 落库，文件已删除。随后驳回
  `76611344d869`，技能目录未产生（fail-closed 生效）。
- **Mock 文案**：`MOCK_APPROVAL_WAIT` 临时置 3 秒驱动删除分支，事件序列为
  `approval_required → token × 13 → done`，文案为「⏱ 演示模式同步等待 3 秒未收到决议，
  删除「_accept_probe.txt」已自动取消，未执行。」+「（生产环境为「挂起即返回 + 后台续跑，
  不受此窗口限制。）」；审批记录落 `status='expired'`、`resume_state=NULL`、`executed_at=NULL`，
  未执行删除。

## 8. 评审记录

### v1（初稿）

- 采用「控制台端点直接执行 + confirm 二次确认」，不走图内 `interrupt`：控制台无会话上下文，
  审批单会挂到看不见的会话里。
- 重试必须人工触发，且必须清 `resumed_at`，否则悬挂收尾会误判。
- 二次挂起仍返回 `"done"`，但补会话说明 + 通知 + 审计三件套。
- Mock 只改文案，不改机制（Mock 剧本不是图，worker 无法 resume）。

### v1.1（实现完成）

- `requeue_failed` 必须同时清 `resume_state` 与 `resumed_at` 两列——只清前者时
  `reset_stale_resuming(grace)` 会按旧 `resumed_at` 把刚认领的记录立刻判回 failed
  （v0.35.0 已踩过 TEXT 亲和性下 `resumed_at <= ?` 恒假的坑，改成 REAL 列后仍须显式置空）。
- 控制台三端点统一用 `_admin_guard` 而非 `_acl_identity`：装包/签名/删除属管理动作，
  approver 不应有权限；`tests/test_pack_lifecycle.py` 覆盖 user 角色 403。
- 装包成功判定用 `text.startswith("安装成功")` 而非返回码——`execute_install_sync`
  以中文文案返回失败原因（fail-closed 不抛异常），端点据此转 400 并原样透出文案。
- 删除端点先查 `list_packs()` 的 `platform` 字段再调 `packs.delete_pack()`，避免「先删后报错」；
  测试覆盖平台包不进入 `delete_pack`。
- 签名端点区分三态：`不存在`→404、`签名失败`→400、`领域包…已签名`→200 + 审计；
  未配置 `PACK_SIGNING_KEY` 时 `sign_pack` 返回开放模式说明文案（非失败），端点按 200 透出、
  不写「包签名」审计——开放模式既有语义，本期不改。
- `server/connectors.py` 入站遇审批已同时识别 `approval_required` 与 `approval_pending`，本期无需改动（核对确认）。
- Mock 超时文案改为「演示模式同步等待 120 秒未收到决议…（生产环境为挂起即返回 + 后台续跑，
  不受此窗口限制）」，避免把演示限制误读为生产限制。

### v1.2（人工验收期修复）

人工验收（真实模型 + 控制台）过程中暴露三处缺陷，均在本期范围内修复：

- **发布工具把 `__pycache__` 打进 zip（7.3 遗留，阻塞安装）**：`tools/pack_market_publish.py`
  原用 `rglob("*")` 无过滤，本地 `weather-ops-1.0.0.zip` / `kb-demo-1.0.0.zip` 都含
  `tools/__pycache__/*.pyc`；安装侧 `server/pack_market.py:272-274` 按扩展名白名单拒绝 `.pyc`
  （fail-closed 正确），于是「自己发布的包自己装不上」。改为 `_collect_files()`
  复用 `server.skills._SKILLPACK_TEXT_EXTS` 同一份白名单，跳过 `__pycache__`/`.git`/`.pytest_cache`
  等目录与 `.pyc`/`.pyo`/`.DS_Store`；出现白名单外扩展名直接报错退出（不静默丢弃）。
  两个包已重新发布，zip 内容核验干净。
- **安装成功文案重复**：`server/pack_market.py:431` 把审批前与换名前两次验签结论直接拼接，
  开放模式下二者相同，出现「（开放模式未验签；开放模式未验签）」。改为相同则只保留一份。
- **无中断现场时 `Command(resume=...)` 空跑（v0.35.0 遗留，假成功）**：`CHECKPOINTER=memory`
  下服务重启即丢现场，或对一条本无图上下文的审批点「重试」，LangGraph 会在空会话上起一轮
  全新推理，模型回一句问候却被记成 `resume_state='done'`、`executed_at` 有值——危险操作
  实际未执行，却对外显示成功。`server/agent.py` 的 `resume_aid` 分支改为先 `aget_state()`
  + `_extract_interrupt()` 校验：无中断现场则 yield `error`（「审批对应的中断现场已不存在…
  请重新发起该操作」）并 return，不进入任何推理；worker 据此标 `failed` + 审计。
  `tests/test_agent_llm.py::test_resume_without_interrupt_fails_closed` 断言 `astream_events`
  一次都没被调用。

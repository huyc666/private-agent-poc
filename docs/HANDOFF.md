# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.90**（2026-12-26），统一成员权限与检索授权口径（PLAN P19.2，
  规格 `docs/specs/19.2-kb-authz-unification.md`：§2.4 Q1–Q8 用户拍板、§3 设计、
  §4 AC1–AC10、§6 红绿运行记录、§7 收敛结论、§8 评审整改记录 CR-01–CR-03）。
  上一版 v0.89 为检索质量评测体系与金标基线（P19.1）；更早版本（v0.88 索引 PG 双后端、
  v0.87 Rerank 精排、v0.86 共享知识库协作流、v0.85 增量索引、v0.84 调度失败外发告警等）
  见 `README.md` 版本记录。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- `master`（`.sync-master` worktree）：已同步至 v0.88（`2e636e5`）；v0.89 与 v0.90 均未触碰。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，本地 `core.autocrlf=false`。
- 推送网络：只用直连；直连不可达时暂停推送，不用代理/SSH 绕行。
- 容器：Kiri 上 `poc-pg`（pgvector/pg16）与 `poc-sandbox` 运行中（healthy）；
  PG 连接 `postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`
  （`agent:agent` 认证必失败，容器内无 `agent` 角色）。

## 2. 本轮交付：v0.90（P19.2 统一成员权限与检索授权口径）

- **成员管理查询** `server/kb_members.py`：新增 `has_members(kb)`（`SELECT 1 FROM kb_members
  WHERE kb=? LIMIT 1`，任意行含 removed 即视为启用成员管理）与 `member_snapshot(kb, username)`
  （`{"managed": bool, "state": "active"/"removed"/None, "role": ...}`）。
- **统一召回判定** `server/kb_access.py`：新增常量 `KB_TOOL_DENIED`（"无权访问该知识库，
  请联系管理员或知识库所有者。"）、`kb_recall_allowed(kb, role, department=None,
  username=None, packs_list=None)`（managed → 需 username 且 `membership_state=="active"`；
  removed/无行/无身份/查询异常一律拒绝 fail-closed；未 managed → 回退既有 `kb_allowed`）、
  `current_kb_identity()`（`usage.current_identity` 优先 → 开放模式 `(None,None,None)` →
  `current_user`（`anonymous` 归一为空）+ `auth.current_role()/current_department()`）。
- **包工具执行侧守卫** `server/custom_tools.py` + `server/packs/loader.py`：
  `_guard_pack_tool(tool, pack, allowed_roles, allowed_departments=None, knowledge_bases=None)`
  在 `knowledge_bases` 非空或存在包级白名单时一律包装；`_deny()` 顺序：先
  `pack_scope_denied(pack, allowed_roles, allowed_departments)`（保持多包共享库下各包工具
  按本包角色/部门白名单隔离，既有 `test_24_ac7` 语义与「部门」拒文案），再
  `kb_pack_tool_denied(kbs)`（逐库 `kb_recall_allowed`，ALL 语义，每次调用实时解析身份）；
  `build_tool` 三条分支（MOCK/local/sandbox）透传 `knowledge_bases`；
  `packs/loader.py:70` 传 `knowledge_bases=pack.get('knowledge_bases')`。
- **检索预览** `server/kb_admin.py` + `server/routes/kb_admin.py`：
  `search_preview(..., *, actor_username=None, actor_role=None, actor_department=None)`；
  函数开头 `_actor_recall_denied(name, actor_username, actor_role, actor_department)`
  （未传 actor → 放行；managed 库 → `not kb_access.kb_allowed(kb, actor_role,
  actor_department or "", username=actor_username or None)`；`has_members` 异常 →
  fail-closed 拒绝）→ `KbAdminError("知识库不存在或无权访问")`（HTTP 404）；路由
  `admin_search_kb` 从 `request.state.user` 取 username/role/department 传入。
  `_access_report(kb, role, department, username=None)`：ACL 分支在 username 非空时追加
  `member` 段（异常 `{"managed": None, "state": "error", "role": None}`）；开放模式分支逐字段不变。
  - 口径要点：managed 库 active 放行、removed 即使 admin 也 404；普通非成员用户由管理端点
    守卫 403 拒绝；非成员全局 admin 对已被启用包声明的库保留 18.2 预览全局视图（与
    `/api/kb/source` 的 `kb_allowed` 同口径，既有 `test_kb_sharing_v086::test_ac15` 约束）；
    未声明库的非成员 admin 仍 404；未启用成员管理的库保持既有行为；内部直调不传 actor 不受影响。
- **测试** `tests/test_kb_authz_v19_2.py`（新增，离线 15 例，AC1–AC10）：
  `ac01`（removed 经 local 与 sandbox 构造包工具均被拒且沙箱未发起调用）、`ac01b`（removed 预览拒绝）、
  `ac02`（非成员含 admin 经包工具拒绝）、`ac02b`（普通非成员预览 403、removed admin 404、
  非成员 admin 对声明库 200 全局视图）、`ac03`/`ac03b`（active owner/editor/viewer 放行）、
  `ac04`/`ac04b`（未启用成员管理兼容）、`ac05`（跨用户跨库交错不串数据）、
  `ac06`/`ac06b`（三包守卫覆盖 + 文案不含库名/路径 + 包工具源码自包含）、`ac07`（成员查询异常
  fail-closed）、`ac08`（多库 ALL）、`ac09`（`_access_report` member 段与开放模式不变）、
  `ac10`（文档同步断言）。
- **文档**：`docs/KB_GUIDE.md` 顶部适用版本 → v0.90，§2.7 新增「统一召回口径
  （v0.90 / PLAN 19.2：`kb_recall_allowed`）」表，已知边界删除「包内自包含检索工具不接入
  `kb_members`」旁路并改写；`docs/PLAN.md` 19.2 行加 ✅ 与 spec 引用；`README.md` v0.90 +
  P19 段 + 版本记录；本文件重写。

## 3. 关键文件（v0.90）

- `server/kb_members.py`：`has_members`、`member_snapshot`。
- `server/kb_access.py`：`KB_TOOL_DENIED`、`kb_recall_allowed`、`current_kb_identity`。
- `server/custom_tools.py`：`kb_pack_tool_denied`、`_guard_pack_tool`、`build_tool`。
- `server/packs/loader.py`：`build_tool(..., knowledge_bases=...)` 调用点。
- `server/kb_admin.py`：`search_preview` actor 参数、`_actor_recall_denied`、`_ACTOR_DENIED`、`_access_report`。
- `server/routes/kb_admin.py`：`admin_search_kb` actor 透传。
- `tests/test_kb_authz_v19_2.py`（15 例）、`docs/specs/19.2-kb-authz-unification.md`。
- 沿用的 v0.89 资产：`tools/eval_kb_retrieval.py`、`tools/kb_eval/corpus/`（14 篇）、
  `tools/kb_eval/gold_set.json`（102 条）、`docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.{json,md}`。

## 4. 验证与已知环境坑

- Python 固定用 `.venv\Scripts\python.exe`；`tools/*.py` 同一解释器。
- 跑测试前清空宿主安全删除守卫：`Remove-Item Env:CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR,
  Env:CODEBUDDY_TOOL_CALL_ID`。
- 全量回归推荐环境：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、`EMBED_BACKEND=openai`、
  `EMBED_API_BASE=''`；命令 `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q`。
  `%LOCALAPPDATA%\Temp\pap_pytest_local\run_pytest.py` 已不存在，不要再引用。
- `tools/eval_kb_retrieval.py` 跑 PG 需 `PG_URL=postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`；
  后端合法取值是字面量 `postgres`（不是 `pg`）。
- 写测试/脚本注意：字面量 `citation@3` 等词会被占位符机制改写时，用字符串拼接构造。
- `.sync-master/`（master worktree 副本，`.git/info/exclude` 已忽略）会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 假失败
  （已知既有环境问题，移出 `.sync-master` 后隔离复跑通过，跑完须移回原位）。
- v0.90 验证记录：
  - 红阶段（实现前）：`tests/test_kb_authz_v19_2.py` 15 例 → `11 failed, 4 passed`（4 例为
    active 放行 / 未启用兼容的守卫用例；记录于 spec §6）。
  - 绿阶段：`tests/test_kb_authz_v19_2.py` → `15 passed`（约 7.6s）。
  - 集成冲突与处置：既有 `test_kb_permissions::test_24_ac7_shared_kb_prompt_tool_per_pack_isolation`
    要求含 `knowledge_bases` 的包仍先受 `pack_scope_denied` 约束（CR-01）；既有
    `test_kb_sharing_v086::test_ac15_admin_only_endpoints_unchanged` 要求非成员全局 admin
    预览已声明共享库保持 200（CR-02）→ 预览 actor 判定改用 `kb_allowed` 并同步改写 spec/test。
  - KB 相关子集 `pytest -q -k "kb or knowledge"`：`374 passed / 10 skipped / 1 failed`
    （唯一失败为 `.sync-master` 导致的 `test_kb_rerank::test_ac14` 假失败，临时移出后单独
    `1 passed` 再移回 → 有效 `375 passed / 10 skipped`）。
  - 全量回归：`2 failed, 2650 passed, 40 skipped, 7 warnings in 341.82s`；两个失败均为环境/陈旧断言：
    ① `test_kb_rerank::test_ac14`（`.sync-master` 环境问题，移出后单独通过）；
    ② `test_scheduler_ops_v082::test_p171_docs_and_plan` 断言 README 含 `**版本：v0.8`，
    v0.90 首次跨到 v0.9 使其失效（前例：spec 17.3 已把 v0.83 用例放宽为 `**版本：v0.`），
    已同步放宽为 `**版本：v0.` 并单独复跑 `1 passed` → 有效 **2652 passed / 40 skipped /
    7 warnings**（基线 v0.89 有效 2637/40，+15 为新增用例，无回归）。

## 5. 未决与下一步

- v0.90 收尾：本地提交 `local/domain-packs`（实现 + 测试 + 文档 + 规格），
  只提交 local/domain-packs、不推送、不触碰 `master` / `.sync-master`。
- P19 后续（`docs/PLAN.md`）：19.3 PG 检索性能路径与容量口径修正（依赖 19.1）；
  19.4 扫描件离线 OCR 与表格结构保留；19.5 离线模型交付与加载降级超时；19.6 文档级权限与
  检索质量运营闭环（依赖 19.1/19.2，最后做）。
- v0.89 遗留项（见 `docs/specs/19.1-kb-retrieval-eval.md` §7）：真实 embedding/真实 rerank
  基线复跑（本机不可用，记 skipped）；`Refusal@3=0.000` 拒答缺口；语料为合成文档。
- 表外未决：P11 B 类真实环境验收证据未关闭；计划外第 6 条 fastmcp 4.x/mcp 2.x 跟踪项；
  v0.87 遗留部署项（重建 poc-sandbox 后复测与 `bench_kb_rerank --real`、`PACK_SIGNING_KEY`）。

## 6. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/19.2-kb-authz-unification.md。
v0.90 已交付 P19.2 统一成员权限与检索授权口径：server/kb_members.py（has_members/
member_snapshot）+ server/kb_access.py（kb_recall_allowed/current_kb_identity/KB_TOOL_DENIED）
+ server/custom_tools.py（knowledge_bases 守卫：先 pack_scope_denied 再逐库 kb_recall_allowed）
+ server/kb_admin.py（search_preview actor 校验用 kb_allowed、_access_report member 段）
+ tests/test_kb_authz_v19_2.py 15 例 + 文档回填。
下一步：只提交 local/domain-packs，不推送、不触碰 master/.sync-master；
可继续 P19.3（PG 检索性能路径与容量口径修正）或 P19.4/19.5。
```

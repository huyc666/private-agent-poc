# v0.48.1 包草稿加固（spec）

状态：已实现（2026-12-07）。范围是 v0.48.0 的遗留清理，不引入新能力模型。

## 1. 背景

v0.48.0 端到端验收暴露五处可用性 / 运维缺口：

1. `data/pack_drafts/` 只增不减，pending 草稿无过期机制；
2. 控制台没有独立的包列表接口，验收时只能读 `/api/health` 的 `packs` 字段；
3. `_resolve_doc` 只按字面路径解析，用户说 `uploads/x.md` 时实际文件在
   `uploads/<用户域>/x.md` 或 `uploads/shared/x.md`；
4. G4 沙箱空参失败时，当前只在最终文案里提示，模型没有机会按失败原因修复；
5. 控制台详情把 gaps / 五道门塞在 Markdown 预览里，不便于审批人快速判断。

## 2. 变更

### 2.1 草稿 TTL（AC1）

- 新增 `PACK_DRAFT_TTL_DAYS`，默认 30。
- `cleanup_expired_drafts(now=None)` 只删除 `status == "pending"` 且
  `created_ts` 早于 `now - TTL` 的草稿；confirmed / discarded 保留作审计。
- 触发点：`list_drafts()` 与 `draft_pack_from_doc()` 入口，惰性清理，不新增定时任务。

### 2.2 包列表接口（AC2）

- `GET /api/packs` → `{"packs": packs.list_packs()}`。
- 只读；字段沿用 `packs.list_packs()`，前端不再依赖 `/api/health`。

### 2.3 文档路径解析（AC3）

`_resolve_doc(doc_path, username)` 按顺序尝试：

1. 字面相对路径（兼容 `docs/…`、`uploads/shared/…`）；
2. `uploads/<用户域>/<文件名>`；
3. `uploads/shared/<文件名>`。

安全边界：解析结果必须仍在 `TOOL_WORKSPACE` 内；若位于 `uploads/`，只允许
`uploads/shared/**` 或 `uploads/<本人域>/**`，拒绝读取其他用户域。返回的
`rel` 是实际命中路径，写入草稿 `source.path`。

### 2.4 G4 失败回灌（AC4）

- 生成循环仍最多 2 次：第一次失败原因若是 G4（沙箱空参执行异常），把
  `gates["G4"]["issues"]` 截断后回灌给模型，要求修正工具参数默认值 / 导入 /
  返回值后重出完整 JSON；JSON 解析失败的重试逻辑保持不变。
- 第二次仍失败则照常落草稿并标注 G4 fail，不阻断人工判断。
- G1/G2/G3/G5 失败不触发重试（属结构 / 溯源问题，重试收益低且可能掩盖问题）。

### 2.5 控制台徽标（AC5）

- 详情元信息下方新增五道门徽标：pass 绿、fail 红、skipped 灰，hover 显示 issues。
- gaps 以列表展示；无 gaps 显示「无」。

## 3. 验收

- AC1：构造 31 天前 pending 草稿 → `list_drafts()` 后文件消失；confirmed 保留。
- AC2：`GET /api/packs` 返回 ≥10 个包，字段含 name/version/status/enabled。
- AC3：同一文件名分别放本人域与 shared，按优先级命中；他人域不可读。
- AC4：monkeypatch `run_gates` 首次 G4 fail、二次 pass，断言 LLM 调用 2 次且落草稿；
  两次均 fail 时草稿仍落盘且文案含「未通过的门」。
- AC5：`web/console.html` 含门徽标与 gaps 渲染逻辑（静态断言）。

## 4. 不做

- 不做定时任务 / 后台清理线程；惰性清理足够。
- 不做草稿编辑与既有包升级（留 v0.49.0）。
- 不改五道门判定逻辑与落包审批模型。

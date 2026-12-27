# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.95**（2026-12-27），对话内受约束生成式卡片（PLAN P20.1，规格
  `docs/specs/20.1-generative-ui-cards.md`，Q1–Q8 推荐项与 ECharts 本地 vendor 已获用户批准）。
- 上一版 **v0.94**（P19.6 文档级权限与检索质量运营闭环）已本地提交 `a691b95`；更早版本
  含 v0.93（19.5 离线模型）、v0.92（19.4 离线 OCR/xlsx）、v0.90（19.2 统一授权）、
  v0.84（17.3 调度失败外发告警），明细见 git 与 `README.md` 版本记录。
- **v0.95 已本地提交到 local/domain-packs**（未推送）。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- `master`（`.sync-master` worktree）：未触碰；`.sync-master` 目录仍在本地（会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure`
  假失败，全量回归时临时移出并在 finally 移回）。
- 开发服务：`http://127.0.0.1:7100` 已用最新代码在后台运行（`MODEL_NAME=deepseek-flash`，
  live 模式，日志 `tmp_v95_server.out.log` / `tmp_v95_server.err.log`）。
- 容器：Kiri（`poc-pg`、`poc-sandbox`）。

## 2. 本轮交付：v0.95（P20.1 对话内生成式卡片）

- `server/ui_cards.py`（纯标准库）：`validate_card` / `build_tool_output` /
  `parse_ui_cards`；`UI_CARD_TAG="pap-ui-card"`、`MAX_CARDS_PER_MESSAGE=8`。
  白名单 4 类：`stat_group`、`table`、`bar_chart`、`form`；拒未知键/非法 field type，
  限制 title≤80、列≤30×行≤200、bar 1–30 非负有限数值、form 1–20 字段。
- 工具 `render_ui_card(card: dict)` 在 `server/tools_builtin.py`，于
  `server/tools_admin.py` 的 `BUILTIN_TOOLS` 与 `builtin_langchain_tools()` 两处注册；
  ValueError 转为「卡片生成失败（未生成卡片）：…」纯文本，不产标签不中断流。
- `server/agent/streaming.py`：仅 `on_tool_end` 且 `name=="render_ui_card"` 时调
  `parse_ui_cards` 剥离标签并逐个 yield `{"type":"ui_card","card":...}`；其他工具同名标签
  不解析；正文 `<pap-ui-card>` 只当普通文本。
- 持久化：`server/routes/chat.py` 收集前 8 张 `ui_card`（超出不透传），写入 `extra` 新 dict
  `{"citations":[...],"ui_cards":[...]}`（无卡片时仍沿用旧 citations list 或 None）；
  `if collected or ui_cards_list` 保证纯卡片回复也落库。`sessions.history` 兼容旧 list、
  新 dict 与坏 JSON（旧 list 不新增 `ui_cards` 键）。
- 提示词：`config.UI_CARD_PROMPT` 在 `runtime.py` 静态提示与 `_dynamic_prompt` 兜底两处拼接。
- 前端：`web/assets/chat/ui-cards.js`（纯 `createElement`/`textContent`，无 innerHTML/eval），
  表格排序（数值优先、asc→desc→原序）、ECharts 柱状图（`tooltip.renderMode='richText'`，
  无 `window.echarts` 时回退 `.ui-chart-fallback` 文本）、表单必填校验与提交回流。
  `main.js`：`addMsg` 第 4 参 `uiCards`、`streamCards` 流末渲染、`submitCardForm(text)`、
  历史传 `m.ui_cards`。样式在 `chat.css` 末尾。
  人工反馈柱状图显示不全已修：`.msg.has-ui-cards` 撑宽气泡（避免 `width:fit-content` 被正文
  挤窄）、`grid.containLabel` 留边 + 长标签旋转、`tooltip.confine:true`、挂 DOM 后及
  `ResizeObserver`/下一帧自动 `inst.resize()`；前端改动 Ctrl+F5 即可生效无需重启后端。
- ECharts vendor：`web/vendor/echarts.min.js`（5.6.0，1,034,102 B，SHA256
  `BF4A223524E40B77C304BEC67E1222CF551F14880CF42C69DC046558E11C07B1`）与
  `ECHARTS_LICENSE.txt`；`index.html` 在 `main.js` 前引 `/vendor/echarts.min.js`。
- 测试：`tests/test_ui_cards_v20_1.py` 10 例（含 Node v24.22.0 子进程 DOM stub 断言）。

## 3. 验证与常用环境口径

- Python：`.venv\Scripts\python.exe`；测试前清空 `CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR`、
  `CODEBUDDY_TOOL_CALL_ID`；全量回归 env：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、
  `EMBED_BACKEND=openai`、`EMBED_API_BASE=''`。
- 本项单测：10 passed；与 citation/module boundaries/agent_llm/sessions 相邻回归合计
  83 passed, 2 skipped。全量回归（临时移出 `.sync-master` 并 finally 移回）：首跑
  2706 passed, 43 skipped（仅 5 条旧 HANDOFF 关键词断言失败），补齐 HANDOFF 版本关键词与
  提交短语后这 5 条定向复跑全部通过（有效 **2711 passed, 43 skipped**）。
- 真实模型实测（`deepseek-flash` 经本地服务 `/api/chat`）：一轮请求产出 4 类卡片（SSE 4 个
  `ui_card`，token 正文零 `pap-ui-card` 泄漏，history 返回 4 张 `ui_cards`）；故意传
  `type="iframe"` 返回 `卡片生成失败（未生成卡片）：card.type 不在白名单内：'iframe'`
  且 `ui_card=0`；表单格式提交文本走 `/api/chat` HTTP 200 正常回流。临时验收账号已清理。
- 工具/代码变更若涉及前端渲染行为，建议重启开发服务后用真实 flash 模型（`.env` 的
  `MODEL_NAME`）实际提问验证出卡效果与表单回流。

## 4. 未决与下一步

- 提交口径沿用历史约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master
  （`local/domain-packs` 永不推送）；v0.95 是否 cherry-pick 到 `master`（本项无内部监管敏感
  内容）待用户确认。
- 真实模型人工验收：让模型画 4 类卡、故意传非法字段看重试、表单填写发送、刷新历史回放。
- 表外既有未决：P11 B 类真实环境验收证据未关闭；fastmcp 4.x/mcp 2.x 跟踪项；v0.87 遗留部署项。

## 5. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/20.1-generative-ui-cards.md。
v0.95 已交付 PLAN 20.1 对话内受约束生成式卡片（render_ui_card 工具、<pap-ui-card> 剥离 SSE、
extra 持久化兼容、ui-cards.js 纯 DOM 渲染 + 本地 ECharts 5.6.0、表单回流 send()）。
单测 tests/test_ui_cards_v20_1.py 10 例全绿。下一步：确认本地提交与真实模型人工验收。
```

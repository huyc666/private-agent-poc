# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.92**（2026-12-26），扫描件离线 OCR 与表格结构保留（PLAN P19.4，规格
  `docs/specs/19.4-kb-ocr-xlsx.md`：§2.4 Q1–Q8 用户全采推荐、§3 设计、§4 AC1–AC10、
  §5 红测试清单、§6 红运行记录、§7 收敛结论、§8 评审整改记录）。上一版 v0.91 为 PG
  检索性能路径与容量口径修正（P19.3），v0.90 为统一成员权限与检索授权口径（P19.2），
  v0.89 为检索质量评测体系与金标基线（P19.1），v0.88 为知识库索引 PG 双后端与容量基线
  （P18.4），v0.84 为调度失败外发告警等（更早版本见 `README.md` 版本记录）。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- `master`（`.sync-master` worktree）：仍停在 v0.88（`2e636e5`）；v0.89–v0.92 均未触碰。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，本地 `core.autocrlf=false`。
- 推送网络：只用直连；直连不可达时暂停推送，不用代理/SSH 绕行。
- 容器：Kiri 上 `poc-pg`（pgvector/pg16）与 `poc-sandbox` 运行中（healthy）；
  PG 连接 `postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`
  （`agent:agent` 认证必失败，容器内无 `agent` 角色）。

## 2. 本轮交付：v0.92（P19.4 扫描件离线 OCR 与表格结构保留）

- **页级离线 OCR** `tools/kb_parsers.py`：
  - 新增 `ParseResult(text, anchors, warnings)`（`warnings` 默认空列表）、
    `parse_document_report(path) -> ParseResult`；`parse_document(path) -> (text, anchors)`
    保持二元组兼容包装（PDF 无可用页时抛 `KbParseError`，文案取自首条告警或「扫描件」）。
  - PDF 逐页判定：`PdfReader` 文本层非空直接用；空页才走 OCR——`pypdfium2` 按
    `KB_OCR_RENDER_SCALE`（默认 2.0）渲染为 PIL Image，`_ocr_page_image(image)` 调用
    `rapidocr_onnxruntime.RapidOCR`（懒加载缓存 + `threading.Lock`，模型随 wheel 内置；
    `KB_OCR_MODEL_DIR` 可覆盖，缺三个模型文件即 `_OcrUnavailable` 降级）。
  - 配置：`KB_OCR_ENABLED` 默认 1（`0/false/no/off` 关闭）；`KB_OCR_MIN_CONFIDENCE`
    默认 0.60（页平均置信度按字符数加权，低于阈值仍入库但告警「请人工核对」）；
    `KB_OCR_MAX_PAGES` 默认 50（0 不限，超限页汇总告警一条）；渲染倍率非法/超范围回落默认。
  - 告警/错误：空页 OCR 无文字 `第N页无文本层且 OCR 未识别出文字，已跳过`；OCR 关闭
    `第N页无文本层且 OCR 未开启（KB_OCR_ENABLED=0），已跳过`；OCR 不可用
    `第N页无文本层且 OCR 不可用（{reason}），已跳过`；异常 `第N页 OCR 失败（{Type}），已跳过`；
    全文档无可用页抛 `KbParseError` 含「扫描件」；混排 PDF 文本页不受影响。
  - OCR 页仍输出 `## 第{page_no}页` 与 `{"kind":"page","a":page_no}` 锚点。
- **xlsx 表格结构保留** `tools/kb_parsers.py::_parse_xlsx_report`：
  - `load_workbook(read_only=False, data_only=True)`，按 `ws.merged_cells.ranges` 用左上角值
    填充覆盖区域；trim 空尾行/列；`## {sheet}` + `工作表：{sheet}`（锚点 None）。
  - 首个「≥2 个非空有效单元格且其后仍有非空行」的行作表头：`第{r}行（表头）：A列={h}｜…`；
    数据行 `第{r}行：A列（{h}）=v｜…`（只列有效单元格，空表头回退 `列{letter}`）；表头前
    标题行或无表头 Sheet 输出 `第{r}行：A列=v`；行号为实际 Excel 行号，锚点仍
    `{"kind":"sheet","sheet":sheet,"a":r}`。空 Sheet 跳过，全空抛既有 `KbParseError`。
- **构建告警通道** `tools/build_kb.py`：
  - `_load_document(p, kb_dir, expected_sha=None, warnings=None)` 保持四元组返回，内部改用
    `parse_document_for_build`（正常走 `parse_document_report`；若 `parse_document` 被测试/
    钩子替换则尊重替换并包装为 `ParseResult`）并把告警以 `(doc, msg)` 追加到传入列表。
  - `_parse_and_embed` 返回 `warnings`；SQLite/PG 的 full/incremental/noop 返回均含
    `"warnings": [[doc, msg], ...]`；`_print_warnings()` 输出
    `WARNING：N 条解析告警（相关文档已部分入库或跳过，请人工核对）：` 与逐条
    `  - {doc}：{msg}`，在 `_print_failed` 之后调用；告警不写入索引 meta。
- **依赖与离线治理**：`requirements.txt` 新增 `rapidocr-onnxruntime>=1.4,<1.5` 与
  `pypdfium2>=5,<6`；venv 已安装 rapidocr-onnxruntime 1.4.4 / pypdfium2 5.16.1（及
  opencv-python 5.1.0.95 / pyclipper 1.4.0 / Shapely 2.2.0 / six 1.17.0）；重生成
  `requirements.lock`（153 包）/`requirements-dev.lock` 与 `docs/sbom/pap-0.74.cdx.json`，
  `tools/lock_deps.py --check` 一致。
- **文档**：`.env.example` 新增 KB_OCR_* 五键；`docs/DEPLOYMENT.md` 步骤 7 增 OCR/xlsx 小节；
  `docs/KB_GUIDE.md` 适用版本 v0.92、新增 §3.5、更新 §6.2/§7.4；`docs/PLAN.md` 19.4 行加 ✅
  与 spec；`README.md` v0.92 + P19 段 + 版本记录；`docs/specs/19.4-kb-ocr-xlsx.md` 回填
  §4–§8。
- **测试** `tests/test_kb_ocr_xlsx_v19_4.py`（15 例，覆盖 fake OCR 页级触发/低置信/禁用/
  不可用/全空/页数上限/渲染倍率、xlsx 表头/合并/多 Sheet/无表头/空表头、锚点兼容、构建
  warnings full+noop、依赖锁/SBOM、socket 阻断、真实 OCR 冒烟、19.1 基线复核、文档回填）；
  既有 `tests/test_kb_citation.py::test_ac5_sheet_slide_view` 断言随新表格格式更新为
  `A列（假别）=年假` / `B列（天数）=5` 等。

## 3. 关键文件（v0.92）

- `tools/kb_parsers.py`：`ParseResult`、`parse_document_report`、`_parse_pdf_report`、
  `_parse_xlsx_report`、`_get_ocr_engine`、`_render_pdf_page`、`_ocr_page_image`。
- `tools/build_kb.py`：`_print_warnings`、`_load_document`、`_parse_and_embed`、full/
  incremental（SQLite/PG）返回 `warnings`。
- `requirements.txt`、`requirements.lock`、`requirements-dev.lock`、
  `docs/sbom/pap-0.74.cdx.json`。
- `tests/test_kb_ocr_xlsx_v19_4.py`、`tests/test_kb_citation.py`、
  `docs/specs/19.4-kb-ocr-xlsx.md`。
- 沿用资产：`server/kb_index_pg.py`、`server/kb_admin.py`、`tools/eval_kb_retrieval.py`、
  `tools/kb_eval/`、`docs/reviews/2026-12-26-plan-19.{1,3}-*.{json,md}`。

## 4. 验证与已知环境坑

- Python 固定用 `.venv\Scripts\python.exe`；`tools/*.py` 同一解释器。
- 跑测试前清空宿主安全删除守卫：`Remove-Item Env:CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR,
  Env:CODEBUDDY_TOOL_CALL_ID`。
- 全量回归推荐环境：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、`EMBED_BACKEND=openai`、
  `EMBED_API_BASE=''`；命令 `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q`。
- 测试测试解析器时注意：`tests/test_kb_ingestion.py::_mk_pdf` 用 Helvetica 字体，中文文本
  会乱码/不显示，PDF 文本层夹具用 ASCII；OCR 结果（fake 或真实）不受此限制。
- `parse_document` 会再解析一次文档，fake OCR 队列需按实际解析次数提供响应。
- PG 集成测试：`RUN_PG_TESTS=1`、`PG_URL=postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`；
  后端合法取值是字面量 `postgres`（不是 `pg`）。
- `.sync-master/`（master worktree 副本，`.git/info/exclude` 已忽略）会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 假失败
  （已知既有环境问题，移出 `.sync-master` 后隔离复跑通过，跑完须移回原位）。
- 本机系统日期已到 2026-12-27，而项目版本日期/规格产物约定为 2026-12-26。
- v0.92 验证记录：
  - 红阶段：`tests/test_kb_ocr_xlsx_v19_4.py` → `12 failed, 2 passed, 1 skipped`（缺实现/
    依赖/SBOM/文档；ac09/ac14 通过，ac13 因缺 rapidocr/pypdfium2 跳过；spec §6）。
  - 实现后：安装依赖并修正测试夹具（Helvetica 文本页 ASCII、fake OCR 响应数）后，
    `-k "not ac11 and not ac15"` → `13 passed`（含真实离线 OCR 冒烟 ac13）；依赖锁与 SBOM
    补齐后待全量复核。
  - 既有回归专项：`tests/test_kb_ocr_xlsx_v19_4.py tests/test_kb_ingestion.py
    tests/test_kb_citation.py -k "not ac15"` → `73 passed, 2 skipped, 1 deselected`
    （修正 `test_ac5_sheet_slide_view` 旧格式断言后）。
  - 全量回归：`.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q`（临时移出
    `.sync-master` 后运行并已移回）→ **2676 passed, 43 skipped, 7 warnings in 617.96s**。
    未设 `RUN_PG_TESTS`（19.3 的 3 个 PG 集成用例跳过，43 skipped = 既有 40 + 3；另设
    `RUN_PG_TESTS=1` 专项 12 passed），故有效合计 **2679 passed / 40 skipped**；基线
    v0.91 有效 2664 passed / 40 skipped，新增 `test_kb_ocr_xlsx_v19_4.py` 15 例。
    修复兼容分派后相关合集 `115 passed, 2 skipped in 56.73s`。

## 5. 未决与下一步

- v0.92 收尾：本地提交 `local/domain-packs`（实现 + 测试 + 文档 + 规格 + 依赖锁/SBOM），
  只提交 local/domain-packs、不推送、不触碰 `master` / `.sync-master`。
- P19 后续（`docs/PLAN.md`）：19.5 离线模型交付与加载降级超时；19.6 文档级权限与检索质量
  运营闭环（依赖 19.1/19.2，最后做）。用户已要求依次推进 19.3 → 19.4 → 19.5，每项 spec-first。
- 19.4 遗留/注意：OCR 仅处理 PDF 空页，图片文件（png/jpg）不在解析白名单；xlsx 公式值依赖
  Excel 保存时的缓存（`data_only=True`，无缓存显示空）；扫描件 OCR 质量取决于原始清晰度，
  低置信页需按告警人工核对；真实 OCR 冒烟为英文/数字图像，中文真实扫描件质量待真实业务样本复核。
- 表外未决：P11 B 类真实环境验收证据未关闭；计划外第 6 条 fastmcp 4.x/mcp 2.x 跟踪项；
  v0.87 遗留部署项（重建 poc-sandbox 后复测与 `bench_kb_rerank --real`、`PACK_SIGNING_KEY`）。

## 6. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/19.4-kb-ocr-xlsx.md。
v0.92 已交付 P19.4：tools/kb_parsers.py 页级离线 OCR（rapidocr-onnxruntime + pypdfium2）+
xlsx 表头/行号/合并单元格保留 + ParseResult/parse_document_report + tools/build_kb.py
warnings 全路径透出 + 依赖锁/SBOM + tests/test_kb_ocr_xlsx_v19_4.py 15 例 + 文档回填。
下一步：只提交 local/domain-packs，不推送、不触碰 master/.sync-master；
随后按用户要求继续 P19.5（离线模型交付与加载降级超时）。
```

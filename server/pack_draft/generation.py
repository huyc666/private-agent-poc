"""文档转草稿的生成编排（重试、门禁、落草稿）。"""
import hashlib
import json
import re
import time
from .. import audit, config, packs, usage
from ..state import STATE
from . import diff as _diff, gaps as _gaps, gates as _gates, parsing as _parsing, postprocess as _postprocess, store as _store, text as _text
_GEN_SYSTEM = f'你是领域包生成器。阅读用户给出的业务文档，产出一个领域包 spec（JSON）。\n只输出一个 ```json 代码块，不要输出其他内容。schema：\n{{\n  "name": "kebab-case 包名",\n  "description": "一句话说明包做什么（展示给模型判断何时使用）",\n  "prompt": "角色提示词（给模型的系统提示，须自包含关键阈值、公式与审批规则）",\n  "permissions": ["read_data"],\n  "models": [{{"id": "模型id", "purpose": "用途",\n    "thresholds": [{{"name": "参数名", "env": "环境变量名或null",\n      "value": "文档给出的数值（provided 必填）",\n      "expr": "表达式", "op": "比较符", "status": "provided|derived|missing",\n      "source_quote": "文档原文片段"}}],\n    "formulas": [{{"name": "公式名", "expr": "表达式",\n      "status": "derived|missing", "source_quote": "文档原文"}}]}}],\n  "tools": [{{"name": "snake_case", "code": "完整 Python 源码"}}],\n  "skills": [{{"name": "kebab-case", "description": "...",\n    "instructions": "操作指令"}}]\n}}\n硬规则：\n1. 阈值三态：文档直接给出数值 → provided（必须有 env/value/expr/op/source_quote）；value 只写数值本身，不带单位，env 的值必须等于该数值；\n   由其他条件推导 → derived（env 必须为 null，参数须在工具字段暴露）；\n   文档没给 → missing（进 gaps，不编造数值）。\n   常量比较阈值（如「结果大于 0」）属于 derived：expr/op 保留比较口径，env 为 null，不要标 provided。\n2. source_quote 必须逐字摘自文档原文。\n3. 工具代码只能 import 标准库（math/json/re/datetime/os 等），禁止 subprocess/ctypes/socket/importlib/eval/exec/getattr/__import__；os 只能用 os.environ / os.getenv，使用 os 前必须先写 import os。阈值经 os.environ 读取，代码里的默认值必须与阈值 value 一致。\n4. 每个工具函数需要 docstring；参数注解只用 str/int/float/bool。\n5. 工具不超过 {packs.SPEC_MAX_TOOLS} 个，技能不超过 {packs.SPEC_MAX_SKILLS} 个。\n6. prompt 必须自包含关键标准（阈值数值、计算公式、审批要求），不能只写角色；控制在 800 字以内。\n7. 公式与比较符只使用 ASCII 数学符号：+ - * / %、< <= > >= == !=；不要使用 ×、÷、−、≤、≥、≠ 等 Unicode 符号。formulas[].expr 只写数值表达式（变量、常量、四则、比较），禁止写 True/False 等布尔常量；布尔判断（如是否允许付款）放到工具代码或阈值 expr 的比较式里。\n8. 工具内的动态公式统一 `from formula_eval import evaluate`，调用 `evaluate(表达式, {{变量: 数值}})`；不要使用 eval/exec，也不要重复实现公式解析。包会自动携带 formula_eval.py。\n9. 更新既有包时，现有 spec 的 models 与 env 必须保留，并按新文档调整；只有文档明确取消某项规则时才删除。无法判断时保留旧规则，不要清空 models。\n10. 文档中的百分比标准（费率、比例、折扣等）必须写入 models 的 thresholds（value 可为小数或百分数），不能只写在工具代码里。\n11. 文档明确写「由各单位自行确定」「另行规定」「不作统一规定」的标准，必须建一条 missing 阈值并进入 gaps，不能省略。'

async def draft_pack_from_doc(doc_path: str='', doc_text: str='', requirements: str='', target_pack: str='') -> str:
    """从文档生成领域包草稿：生成 → 五道门 → 落草稿仓。失败不落任何文件。

    target_pack 非空时生成既有包的更新草稿：读取当前包内容注入提示词，
    包名锁定目标，落草稿时附 diff（v0.49.0）。
    """
    identity = usage.current_identity.get()
    username = getattr(identity, 'username', '') or 'anonymous'
    role = getattr(identity, 'role', '') or ''
    if STATE.llm is None:
        return '生成失败：文档转包需要真实模型支持（当前为 Mock 模式，不产生草稿）'
    gen_started = time.perf_counter()
    metrics = {'model': str(getattr(STATE.llm, 'model_name', '') or getattr(STATE.llm, 'model', '') or ''), 'calls': 0, 'llm_ms': 0, 'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0, 'attempts': []}
    target = str(target_pack or '').strip().lower()
    base_spec = None
    base_json = ''
    legacy_target = False
    if target:
        try:
            base_spec = packs.read_pack_as_spec(target)
        except ValueError as e:
            return f'生成失败：{e}'
        legacy_target = packs.is_legacy_pack(target)
        base_json = json.dumps(base_spec, ensure_ascii=False, indent=2)
        if len(base_json) > 200000:
            return '生成失败：既有包内容超过 20 万字符，无法注入生成上下文；请先精简该包'
    text = ''
    rel = ''
    raw_bytes = b''
    if (doc_path or '').strip():
        doc_file, rel, err = _parsing._resolve_doc(doc_path, username)
        if doc_file is None:
            return f'生成失败：{err}'
        try:
            raw_bytes = doc_file.read_bytes()
            text = raw_bytes.decode('utf-8', errors='replace')
        except OSError:
            return '生成失败：文档不存在或不可读'
    elif (doc_text or '').strip():
        text = doc_text
        raw_bytes = text.encode('utf-8')
        rel = '（对话粘贴）'
    else:
        return '生成失败：请提供 doc_path（uploads/ 下的文档）或 doc_text（直接粘贴）'
    if not text.strip():
        return '生成失败：文档内容为空'
    if len(text) > config.PACK_DRAFT_MAX_DOC_CHARS:
        return f'生成失败：文档超过 {config.PACK_DRAFT_MAX_DOC_CHARS} 字符上限（不静默截断），请拆分或精简后重试'
    _store.cleanup_expired_drafts()
    if _store._pending_count() >= config.PACK_DRAFT_MAX_PENDING:
        return f'生成失败：待确认草稿已达上限（{config.PACK_DRAFT_MAX_PENDING} 份），请先确认或丢弃部分草稿'
    from .. import tools_builtin
    doc_redacted = tools_builtin._redact_secrets(text)
    from langchain_core.messages import HumanMessage, SystemMessage
    human = f'文档如下：\n\n{doc_redacted}'
    if requirements.strip():
        human += f'\n\n补充要求：{requirements.strip()}'
    if base_spec is not None:
        human += f'\n\n这是对既有领域包「{target}」的更新。包名必须保持 {target}。请先对照下面的现有内容，再输出完整的新 spec（不是补丁）；未要求改动的部分保持原样，不要无故删除现有规则模型（models）、工具、技能或环境变量。新文档调整阈值时，请在新 models 中保留对应阈值并更新 expr/env/source_quote，不要只改工具代码。\n\n现有包 spec：\n```json\n{base_json}\n```'
    messages = [SystemMessage(content=_GEN_SYSTEM), HumanMessage(content=human)]
    spec = None
    gaps: list[str] = []
    gates: dict = {}
    spec_bytes = b''
    doc_norm = _text._norm_ws(text)
    last_err = ''
    old_model_count, old_threshold_count = _gaps._rule_stats(base_spec or {})
    max_attempts = 3
    gate_retried = False
    g2_retried = False
    for attempt in range(max_attempts):
        try:
            output = await _parsing._invoke_llm(messages, metrics)
        except Exception as e:
            return f'生成失败：模型调用异常（{type(e).__name__}）'
        parsed, parse_err = _parsing._parse_spec_output(output)
        if parsed is None:
            last_err = parse_err
            if attempt < max_attempts - 1:
                messages.append(HumanMessage(content='上一次输出不是合法 JSON，请只输出修正后的一个 ```json 代码块。\n上一次输出（截断）：\n' + (output or '')[:4000]))
                continue
            return f'生成失败：模型输出解析失败（{last_err}），未落任何草稿'
        spec = parsed
        if target:
            name = target
        else:
            name = re.sub('[^a-z0-9-]+', '-', str(spec.get('name') or '').strip().lower()).strip('-')
            if not packs.NAME_PATTERN.match(name or ''):
                name = 'pack-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]
            if (packs._packs_dir() / name).exists():
                return f'生成失败：领域包「{name}」已存在，请先删除或改名'
        spec['name'] = name
        _postprocess._ensure_tool_imports(spec)
        spec, gaps = _postprocess._postprocess_spec(spec, doc_norm, base_spec)
        if base_spec is not None:
            old_version = str(base_spec.get('version') or '').strip()
            if old_version and (not str(spec.get('version') or '').strip()):
                spec['version'] = old_version
            old_env = base_spec.get('env') or {}
            new_env = spec.get('env') or {}
            for k in list(new_env):
                if not str(new_env[k] or '') and str(old_env.get(k) or ''):
                    new_env[k] = str(old_env[k])
        new_model_count, new_threshold_count = _gaps._rule_stats(spec)
        lost_rules = bool(base_spec is not None and old_model_count and (not new_model_count or (old_threshold_count and (not new_threshold_count))))
        spec_bytes = json.dumps(spec, ensure_ascii=False).encode('utf-8')
        if len(spec_bytes) > config.PACK_DRAFT_MAX_TOTAL_BYTES:
            return f'生成失败：草稿超过 {config.PACK_DRAFT_MAX_TOTAL_BYTES // 1024}KB 上限，请精简文档'
        gates = _gates.run_gates(spec, doc_norm, legacy=legacy_target)
        g4 = gates.get('G4') or {}
        g4_failed = g4.get('status') == 'fail'
        g3_syntax = _postprocess._tool_syntax_issues(spec)
        g2 = gates.get('G2') or {}
        g2_failed = g2.get('status') == 'fail'
        parts = []
        retry = False
        if not gate_retried and (g4_failed or g3_syntax or lost_rules):
            gate_retried = True
            retry = True
            if g3_syntax:
                parts.append('上一次生成的工具代码存在 Python 语法错误（G3），请修正后重新输出完整 JSON。\n失败详情：\n' + '\n'.join((str(x)[:400] for x in g3_syntax[:5])))
            if g4_failed:
                issues = '\n'.join((str(x)[:800] for x in (g4.get('issues') or [])[:5]))
                parts.append('上一次生成的工具在沙箱空参调用失败（G4），请修正后重新输出完整 JSON。\n常见原因：必填参数没有默认值、导入被禁模块、函数签名不可空参调用、返回值不是可序列化对象。\n失败详情：\n' + (issues or '（无详情）'))
            if lost_rules:
                old_models_json = json.dumps(base_spec.get('models') or [], ensure_ascii=False, indent=1)
                parts.append(f'上一次输出丢失了既有规则模型：旧包有 {old_model_count} 个模型 / {old_threshold_count} 个阈值，新稿只有 {new_model_count} 个模型 / {new_threshold_count} 个阈值。除非文档明确要求删除，必须在 models 中保留这些阈值，并按新文档更新 expr、env 和 source_quote；不要只改工具代码。\n旧 models：\n```json\n' + old_models_json[:6000] + '\n```')
        if not g2_retried and g2_failed:
            g2_retried = True
            retry = True
            issues = '\n'.join((str(x)[:400] for x in (g2.get('issues') or [])[:5]))
            parts.append('上一次生成的草稿未通过 G2 溯源（source_quote 未在文档中逐字命中）。请重新输出完整 JSON：source_quote 必须逐字摘自文档；无法逐字引用时把该项标为 missing，不要编造引用。\n失败详情：\n' + (issues or '（无详情）'))
        if retry and attempt < max_attempts - 1:
            messages.append(HumanMessage(content='上一次输出需要修正，请重新输出完整 JSON。\n\n' + '\n\n'.join(parts)))
            spec = None
            continue
        if lost_rules:
            gaps.append(f'更新稿未保留既有规则模型（旧包 {old_model_count} 个模型 / {old_threshold_count} 个阈值），落包会被阻止；请补齐 models 或放弃')
        if g2_failed:
            issues = '；'.join((str(x)[:200] for x in (g2.get('issues') or [])[:3]))
            gaps.append('G2 溯源回灌后仍未通过（source_quote 未逐字命中）：' + (issues or '未返回详情'))
        if g3_syntax:
            gaps.append('工具代码语法错误在回灌后仍未修复（G3）：' + '；'.join(g3_syntax[:3]))
        break
    if spec is None:
        return f'生成失败：模型输出解析失败（{last_err}），未落任何草稿'
    draft_id = 'pkd-' + hashlib.sha256(f"{name}|{spec_bytes.decode('utf-8', 'replace')}|{time.time()}".encode('utf-8')).hexdigest()[:16]
    metrics['elapsed_ms'] = int((time.perf_counter() - gen_started) * 1000)
    draft = {'draft_id': draft_id, 'name': name, 'description': str(spec.get('description') or ''), 'status': 'pending', 'created_ts': time.time(), 'created_by': username, 'created_role': role, 'source': {'path': rel, 'sha256': hashlib.sha256(raw_bytes).hexdigest(), 'chars': len(text), 'quote': _text._norm_ws(text)[:200], 'doc_norm': doc_norm}, 'spec': spec, 'gaps': gaps, 'gates': gates, 'metrics': metrics}
    if target:
        draft['update_of'] = target
        draft['legacy_target'] = legacy_target
    _diff._refresh_draft_change(draft, base_spec)
    try:
        _store._save_draft(draft)
    except OSError:
        return '生成失败：草稿写入失败'
    audit.log(username, role, '生成包草稿', draft_id, f"name={name} source={rel} chars={len(text)} calls={metrics['calls']} elapsed_ms={metrics['elapsed_ms']} tokens={metrics['total_tokens']}")
    failed = [g for g, r in gates.items() if r.get('status') == 'fail']
    gate_line = _gaps._gate_line(gates)
    msg = f"已生成包草稿「{name}」{('（更新既有包）' if target else '')}（draft_id: {draft_id}）\n五道门：{gate_line}\n工具 {len(spec.get('tools') or [])} 个 / 技能 {len(spec.get('skills') or [])} 个 / 阈值键 {len(spec.get('env') or {})} 个"
    if gaps:
        msg += f'\ngaps（{len(gaps)}）：' + '；'.join(gaps[:5])
    if metrics['calls']:
        msg += f"\n生成指标：模型调用 {metrics['calls']} 次 / 耗时 {metrics['elapsed_ms'] / 1000:.1f}s / tokens {metrics['total_tokens']}"
    if failed:
        msg += f"\n⚠️ 未通过的门：{'、'.join(failed)}（属于阻断项，处理前不能确认落包）"
    blocking = sum((1 for x in _gaps._gap_items_from_texts(gaps) if x['severity'] == 'blocking'))
    if blocking:
        msg += f'\n⚠️ 阻断级缺口 {blocking} 项，处理前不能确认落包。'
    if target:
        msg += '\n更新差异已写入草稿，preview_pack_draft 可查看。'
    msg += '\n用 preview_pack_draft 查看完整预览，confirm_pack_draft 审批落包。'
    return msg

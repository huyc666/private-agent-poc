// 控制台容量观测页（PLAN 22.7，v0.105）：纯只读，接口数据全部经 esc() 或 textContent 渲染
import { $, esc, api, revealInView } from './api.js';

const BASE = '/api/admin/capacity/metrics';
const POLL_MS = 5000;
let _timer = null;
let _active = false;
let _bound = false;

export function stopCapacityTimer() {
  if (_timer !== null) {
    clearInterval(_timer);
    _timer = null;
  }
}

function syncCapacityTimer() {
  stopCapacityTimer();
  const box = $('capacityAutoRefresh');
  const hidden = typeof document !== 'undefined' && document.visibilityState === 'hidden';
  if (_active && box && box.checked && !hidden) {
    _timer = setInterval(() => { loadCapacitySnapshot(); }, POLL_MS);
  }
}

export function leaveCapacityView() {
  _active = false;
  stopCapacityTimer();
}

export function enterCapacityView() {
  _active = true;
  initCapacityView();
  loadCapacitySnapshot();
  syncCapacityTimer();
}

export function initCapacityView() {
  if (_bound) return;
  _bound = true;
  $('capacityRefresh').onclick = () => { loadCapacitySnapshot(); };
  $('capacityAutoRefresh').onchange = syncCapacityTimer;
  $('capacityRunQuery').onclick = () => {
    queryCapacityRun(($('capacityRunIdInput').value || '').trim());
  };
  $('capacityRecentRows').onclick = (event) => {
    const tr = event.target.closest('tr[data-cap-run]');
    if (!tr) return;
    $('capacityRunIdInput').value = tr.getAttribute('data-cap-run');
    queryCapacityRun(tr.getAttribute('data-cap-run'));
  };
  document.addEventListener('visibilitychange', syncCapacityTimer);
}

function showError(msg) {
  const box = $('capacityError');
  box.textContent = msg;
  box.style.display = 'block';
}

function clearError() {
  const box = $('capacityError');
  box.textContent = '';
  box.style.display = 'none';
}

function fmtNum(v, suffix) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '样本不足（—）';
  return `${esc(Number(v).toFixed(1))}${esc(suffix || '')}`;
}

function fmtStage(v) {
  if (v === null || v === undefined) return '样本不足（—）';
  return fmtNum(v, ' ms');
}

function renderSnapshot(snap) {
  const ma = snap.model_admission || {};
  const limits = ma.limits || {};
  const counters = snap.counters || {};
  const hists = snap.histograms || {};
  const admissionRows = [
    ['模型在途（交互 / 后台 / 合计）', `${esc(ma.interactive ?? '—')} / ${esc(ma.background ?? '—')} / ${esc(ma.total ?? '—')}`],
    ['模型配额上限（交互 / 后台 / 总计）', `${esc(limits.interactive ?? '—')} / ${esc(limits.background ?? '—')} / ${esc(limits.total ?? '—')}`],
    ['业务全局并发槽占用', `${esc((snap.business && snap.business.global) ?? 0)}`],
    ['模型准入 429 次数（超时繁忙）', `${esc(counters.model_429_total || 0)}`],
    ['模型准入 503 次数（准入不可用）', `${esc(counters.model_503_total || 0)}`],
    ['业务槽位 429 次数', `${esc(counters.business_429_total || 0)}`],
    ['模型排队等待 p95', fmtStage((hists.model_wait_ms || {}).p95_ms)],
  ];
  $('capacityAdmissionRows').innerHTML = admissionRows
    .map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join('');

  const pg = snap.pg_pool || {};
  const rr = snap.rerank || {};
  const sched = snap.scheduler || {};
  const loop = snap.loop_lag_ms || {};
  const rrText = (rr.requests || 0) < 20
    ? `样本不足（n=${esc(rr.requests || 0)}<20，暂不据此判告警）`
    : `${esc(((rr.fallback_rate || 0) * 100).toFixed(2))}%（n=${esc(rr.requests)}）`;
  const schedText = (sched.samples || 0) < 20
    ? `样本不足（n=${esc(sched.samples || 0)}<20）`
    : `${esc(((sched.on_time_rate ?? 0) * 100).toFixed(2))}%（n=${esc(sched.samples)}）`;
  const healthRows = [
    ['PG 连接池状态', pg.enabled ? '已启用（PostgreSQL）' : '未启用（当前非 PG 状态库）'],
    ['PG 池等待请求数', pg.enabled ? `${esc((pg.stats && pg.stats.requests_waiting) || 0)}` : '—'],
    ['PG 池获取等待 p95', pg.enabled ? fmtStage((hists.pg_pool_wait_ms || {}).p95_ms) : '—'],
    ['事件循环 lag p95', loop.count ? fmtStage(loop.p95_ms) : '样本不足（—）'],
    ['精排降级率（门槛 n≥20）', rrText],
    ['调度准点率（门槛 n≥20）', schedText],
    ['指标采集内部异常次数', `${esc(snap.metrics_internal_errors_total || 0)}`],
  ];
  $('capacityHealthRows').innerHTML = healthRows
    .map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join('');

  const gpu = snap.gpu_vllm || {};
  if (gpu.status === 'disabled') {
    $('capacityGpuSummary').textContent = '未配置（CAPACITY_SCRAPE_VLLM 未开启或未配置抓取地址）';
  } else if (gpu.status === 'unavailable') {
    $('capacityGpuSummary').textContent = '已配置但当前抓取失败（unavailable），不以 0 冒充';
  } else {
    $('capacityGpuSummary').textContent = 'vLLM 指标已抓取：' + JSON.stringify(gpu.metrics || {});
  }

  const recent = Array.isArray(snap.recent_runs) ? snap.recent_runs : [];
  $('capacityRecentRows').innerHTML = recent.length ? recent.map(r =>
    `<tr data-cap-run="${esc(r.run_id)}"><td>${esc(r.run_id)}</td><td>${esc(r.status || '—')}</td>` +
    `<td>${esc(fmtStage(r.entry_ms))}</td><td>${esc(fmtStage(r.model_wait_ms))}</td>` +
    `<td>${esc(fmtStage(r.ttft_ms))}</td><td>${esc(fmtStage(r.gen_ms))}</td>` +
    `<td>${esc(fmtStage(r.tool_ms))}</td><td>${esc(fmtStage(r.turn_ms))}</td>` +
    `<td>${esc(r.dominant_stage || '—')}</td></tr>`).join('')
    : `<tr><td colspan="9">暂无样本（尚未产生已完成的对话账本）</td></tr>`;

  const rules = Array.isArray(snap.scaling_rules) ? snap.scaling_rules : [];
  $('capacityRuleRows').innerHTML = rules.length ? rules.map(r =>
    `<tr><td>${esc(r.code)}</td><td>${esc(r.severity)}</td><td>${esc(r.advice)}</td></tr>`).join('')
    : `<tr><td colspan="3">当前未触发扩容或降载规则（或样本尚不足）</td></tr>`;
}

function renderLedgerDetail(ledger) {
  const stages = [
    ['entry_ms', '入口/槽位等待'], ['model_wait_ms', '模型准入排队'],
    ['ttft_ms', '模型首字延迟 TTFT'], ['gen_ms', '模型生成耗时'],
    ['tool_ms', '工具执行耗时'], ['turn_ms', '整轮端到端耗时'],
  ];
  $('capacityRunDetail').innerHTML =
    `<p>run_id：<code>${esc(ledger.run_id)}</code>　主导阶段：<b>${esc(ledger.dominant_stage || '—')}</b></p>` +
    `<table><thead><tr><th>阶段</th><th>耗时</th><th>缺失说明</th></tr></thead><tbody>` +
    stages.map(([k, label]) =>
      `<tr><td>${esc(label)}（${esc(k)}）</td><td>${esc(fmtStage(ledger[k]))}</td><td>${esc((ledger.missing_reason || {})[k] || '—')}</td></tr>`).join('') +
    `</tbody></table>`;
}

function revealRunDetail() {
  revealInView($('capacityRunDetail'));
}

export async function loadCapacitySnapshot() {
  const { ok, status, data } = await api(BASE, { cache: 'no-store' });
  if (!ok) {
    showError(`容量指标加载失败（HTTP ${esc(status)}），已保留上次展示数据`);
    return false;
  }
  clearError();
  renderSnapshot(data || {});
  $('capacityStatus').textContent = '已更新（本进程内存统计，重启清零）';
  return true;
}

export async function queryCapacityRun(runId) {
  if (!runId) {
    $('capacityRunDetail').textContent = '请输入要查询的 run_id。';
    revealRunDetail();
    return;
  }
  const { ok, status, data } = await api(BASE + '?run_id=' + encodeURIComponent(runId), { cache: 'no-store' });
  if (!ok) {
    showError(`查询 run 失败（HTTP ${esc(status)}）`);
    revealInView($('capacityError'));
    return;
  }
  clearError();
  if (!data || !data.ledger) {
    $('capacityRunDetail').textContent = '未找到该 run（超出内存最近 256 条保留窗口或进程重启已清空）';
    revealRunDetail();
    return;
  }
  renderLedgerDetail(data.ledger);
  revealRunDetail();
}

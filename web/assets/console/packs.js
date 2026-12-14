// 包市场状态辅助（v0.68）
const PACK_DRAFT_STATUS = {
  pending: ['st-expired', '待确认'],
  confirmed: ['st-ok', '已落包'],
  discarded: ['st-revoked', '已放弃']
};
const PACK_GAP_KIND_LABELS = {
  rules_lost: '规则模型丢失',
  g3_syntax: '工具代码语法错误',
  g2_traceability: '溯源未通过',
  source_quote: '原文依据未命中',
  deferred_standard: '未量化标准',
  percent_standard: '百分比标准',
  missing_threshold: '阈值缺失',
  other: '其他'
};
export function packStatusPill(p) {
  if (p.status === 'ok') return ['st-ok', '正常'];
  if (p.status === 'unavailable') return ['st-expired', '不可用'];
  return ['st-revoked', '异常'];
}
export function packDraftStatusPill(status) {
  const s = PACK_DRAFT_STATUS[status] || ['st-expired', status || '未知'];
  return { cls: s[0], text: s[1] };
}
export function packDraftDuration(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n <= 0) return '—';
  return n < 1000 ? `${Math.round(n)} ms` : `${(n / 1000).toFixed(1)} s`;
}
export function packDraftTokenText(n) {
  const v = Number(n) || 0;
  return v >= 1000 ? `${(v / 1000).toFixed(1)}k` : String(v);
}
export function packDraftGapKindLabel(item) {
  const kind = item && item.kind ? String(item.kind) : '';
  return PACK_GAP_KIND_LABELS[kind] || '其他';
}

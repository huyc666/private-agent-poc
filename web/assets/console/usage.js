// 用量/尺寸格式辅助（v0.68）
import { $ } from './api.js';

export function fmtInt(n) {
  return Number(n || 0).toLocaleString('zh-CN');
}
export function fmtCost(v) {
  const n = Number(v || 0);
  return n ? n.toFixed(4) : '0';
}
export function usageDaysParam() {
  const days = parseInt($('usageDays').value, 10);
  return Number.isFinite(days) && days > 0 ? days : 0;
}

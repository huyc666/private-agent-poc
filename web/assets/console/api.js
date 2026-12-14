// 控制台通用 DOM/请求辅助（v0.68）
import { authHdr } from './auth.js';
export const $ = id => document.getElementById(id);
export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g,
    c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
export function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove('show'), 2600);
}
export function fmtTime(v) {
  if (!v) return '—';
  const d = new Date(v * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
export async function api(path, opts) {
  const r = await fetch(path, Object.assign({ headers: authHdr(
    opts && opts.body ? { 'Content-Type': 'application/json' } : {}) }, opts));
  let d = {};
  try { d = await r.json(); } catch (e) {}
  return { ok: r.ok, status: r.status, data: d };
}

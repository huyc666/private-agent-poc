// 会话标识与时间展示辅助（v0.68）
export function normalizeSessionId(raw) {
  let value = String(raw || '').trim();
  if (!value) return '';
  try {
    const url = new URL(value, location.origin);
    const fromQuery = url.searchParams.get('session') || url.searchParams.get('session_id');
    if (fromQuery) return String(fromQuery).trim();
    value = url.pathname;
  } catch (e) {}
  value = value.split(/[?#]/)[0];
  const parts = value.split('/').filter(Boolean);
  return (parts[parts.length - 1] || '').trim();
}
export function fmtTime(ts) {
  try { return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false }); }
  catch { return ''; }
}

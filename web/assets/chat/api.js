// 非流式 API 请求封装（v0.68）
import { authHdr } from './auth.js';
export async function apiFetch(url, opts = {}) {
  return fetch(url, { cache: 'no-store', ...opts, headers: authHdr(opts.headers) });
}

// 聊天页凭据状态与认证请求头（v0.68 自 index.html 拆分）
export const auth = { apiKey: '' };
export function authHdr(extra) {
  const h = Object.assign({}, extra || {});
  if (auth.apiKey) h['Authorization'] = 'Bearer ' + auth.apiKey;
  // CSRF 纵深（v0.17.37）：cookie 身份的非 GET 请求须带自定义头
  //（跨站表单/导航无法附加，服务端校验；Bearer 路径免校验但附带无害）
  h['X-Requested-With'] = 'XMLHttpRequest';
  return h;
}

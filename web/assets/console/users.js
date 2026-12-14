// 用户状态辅助（v0.68）
export function statusOf(u) {
  if (u.revoked) return ['st-revoked', '已吊销'];
  if (u.expires_at && u.expires_at <= Date.now() / 1000) return ['st-expired', '已过期'];
  return ['st-ok', '正常'];
}

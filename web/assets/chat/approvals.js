// 审批/草稿错误文案（v0.68）
export function draftErrorText(data, status) {
  const map = {
    draft_not_found: '草稿不存在或无权访问。',
    approval_required: 'global 草稿必须经审批确认（请让模型调用 confirm_orchestration_draft）。',
    draft_discarded: '草稿已丢弃，无法确认。',
    target_definition_missing: '目标定义已被删除，无法完成幂等确认；请重新生成草稿。',
    target_exists: '同名编排定义已存在，不做静默覆盖。',
    source_missing: '来源文档已不存在，请重新生成。',
    source_hash_mismatch: '来源文档在确认前已变更，请重新生成。',
    definition_hash_mismatch: '草稿内容与生成时不一致，请重新生成。',
    definition_invalid: '草稿校验失败，请重新生成。'
  };
  const code = (data && data.error) || '';
  if (map[code]) return map[code];
  if (status === 404) return '草稿不存在或无权访问。';
  return (data && data.message) || ('操作失败（HTTP ' + status + '）');
}

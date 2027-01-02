// 知识库索引缺失/损坏时的页面引导：把服务端 400 原文翻译成用户能看懂的问题 + 下一步。
// 由 main.js 通过 createKbGuide(host) 注入 api/toast/auth/showLogin/openModal 与库状态回调，
// 避免再加厚 main.js（受 24.3 定下的 main.js 体积预算约束）。
import { $ } from './api.js';

export function createKbGuide({ api, toast, auth, showLogin, openModal, getKb, loadKb, reload }) {
  function issueOf(message) {
    const m = String(message || '');
    if (m.includes('尚未建立索引')) {
      return {
        title: '这个知识库还没有建立索引',
        what: '索引会把文档切分成可检索的分块，「分块」明细和「检索预览」都要先读取索引，所以现在暂时看不到内容。',
      };
    }
    if (m.includes('不可读或已损坏')) {
      return {
        title: '这个知识库的索引读不出来',
        what: '索引文件可能已损坏或版本不兼容，「分块」明细和「检索预览」暂时不可用，按原始文档重建索引即可恢复。',
      };
    }
    if (m.includes('索引中没有文档') || m.includes('尚未重建')) {
      return {
        title: '索引里还没有这份文档的分块',
        what: '文档可能刚加入知识库，或索引还停留在旧版本，「分块」明细读取的是索引里的内容。',
      };
    }
    return null;
  }
  function how(kb) {
    return `怎么做：点击下方「立即重建索引」，等提示「${kb}」索引已重建后会自动显示分块；`
      + '也可以先关闭弹窗，回到「文档管理」点击「重建所选库索引」。';
  }
  function showGuide(doc, issue) {
    const kb = getKb();
    $('kbChunkTitle').firstChild.textContent = `「${doc}」分块明细 `;
    $('kbChunkMeta').hidden = true;
    $('kbChunkMeta').textContent = '';
    const body = $('kbChunkBody');
    body.innerHTML = '';
    const card = document.createElement('div');
    card.className = 'chunk-card chunk-guide';
    const head = document.createElement('div');
    head.className = 'chunk-guide-title';
    head.textContent = issue.title;
    const why = document.createElement('p');
    why.className = 'chunk-guide-text';
    why.textContent = issue.what;
    const next = document.createElement('p');
    next.className = 'chunk-guide-text';
    next.textContent = how(kb);
    const err = document.createElement('div');
    err.className = 'err';
    err.id = 'kbChunkError';
    const act = document.createElement('div');
    act.className = 'chunk-guide-act';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn primary';
    btn.id = 'kbChunkRebuild';
    btn.textContent = '立即重建索引';
    btn.onclick = async () => {
      btn.disabled = true;
      btn.textContent = '正在重建索引…';
      err.textContent = '';
      const r = await api(`/api/admin/kb/${encodeURIComponent(kb)}/rebuild`, { method: 'POST' });
      if (r.status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
      if (!r.ok) {
        btn.disabled = false;
        btn.textContent = '重新尝试重建索引';
        err.textContent = `重建没有成功：${(r.data && r.data.error) || '请稍后再试'}`;
        return;
      }
      const rb = (r.data && r.data.rebuild) || {};
      if (rb.skipped) {
        btn.disabled = false;
        btn.textContent = '立即重建索引';
        err.textContent = `「${kb}」里还没有可入库的文档，无法建立索引。请先关闭弹窗，在「文档管理」上传文档后再试。`;
        return;
      }
      const failed = (rb.failed || []).length;
      toast(`「${kb}」索引已重建：${rb.docs} 份文档 / ${rb.chunks} 块` +
        (failed ? ` · ${failed} 份失败` : '') + ` · ${rb.elapsed_ms}ms`);
      loadKb();
      reload(doc);
    };
    act.appendChild(btn);
    card.appendChild(head);
    card.appendChild(why);
    card.appendChild(next);
    card.appendChild(act);
    card.appendChild(err);
    body.appendChild(card);
    openModal('kbChunkMask');
  }
  return { issueOf, how, showGuide };
}

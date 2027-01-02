import { auth, authHdr } from './auth.js';
import { apiFetch } from './api.js';
import { sseEvents } from './sse.js';
import { normalizeSessionId, fmtTime } from './sessions.js';
import { draftErrorText } from './approvals.js';
import { setPanelOpen, panelEmpty } from './panels.js';
import { renderUiCards } from './ui-cards.js';

const chat = document.getElementById('chat');
const input = document.getElementById('input');
const sendBtn = document.getElementById('send');

// 输入框自动增高（上限约 6 行，超出内部滚动）：修复多行输入与占位文案被截断
function autoGrow() {
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 168) + 'px';
}
input.addEventListener('input', autoGrow);
let sessionId = localStorage.getItem('poc_session') || null;  // 页面刷新/重启后恢复同一会话

// 用户标识（token 计量维度）：URL ?user=xxx 优先，否则 localStorage，缺省 anonymous
let userId = new URLSearchParams(location.search).get('user')
  || localStorage.getItem('poc_user') || 'anonymous';
const userBadge = document.getElementById('userBadge');
// ---- API 认证（AUTH_ENABLED=true 时生效）----
// v0.17.37 P0-2：凭据不落 localStorage——pat- 登录态走 HttpOnly Cookie
//（JS 不可读，XSS 窃取面消除；登录/注销由服务端 Set-Cookie 管理），
// pak-「用 Key 进入」仅存 JS 内存（刷新即失）。
try { localStorage.removeItem('poc_key'); } catch (e) {}   // 清历史版本残留令牌
let authMode = false;
// ---- 登录框（账号密码 → pat- 令牌；或直接粘贴 pak- API Key）----
const loginMask = document.getElementById('loginMask');
let hasIdentity = false;   // 最近一次 health 轮询确认当前凭据有效（决定登录框是否可取消）
function showLogin(msg) {
  document.getElementById('loginErr').textContent = msg || '';
  document.getElementById('logoutBtn').style.display =
    (authMode && !auth.apiKey) ? '' : 'none';   // cookie 登录态可注销；pak- Key 用用户菜单退出
  // 切换账号模式（当前凭据仍有效）：点窗口外或 Esc 可取消；真正未登录时不可关
  loginMask.dataset.switch = hasIdentity ? '1' : '';
  document.getElementById('loginHint').style.display = hasIdentity ? '' : 'none';
  loginMask.classList.add('open');
  setTimeout(() => document.getElementById('loginUser').focus(), 50);
}
function hideLogin() { loginMask.classList.remove('open'); delete loginMask.dataset.switch; }
// 切换模式取消：点遮罩空白处关闭（窗口内点击不关），Esc 同效
loginMask.addEventListener('click', e => {
  if (e.target === loginMask && hasIdentity) hideLogin();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && loginMask.classList.contains('open') && hasIdentity) hideLogin();
});
function useCredential(v) {
  auth.apiKey = v;   // pat- 登录传 ''（身份在 HttpOnly Cookie）；pak- Key 仅存内存
  // 切换身份后不得残留上一身份的上下文（v0.17.29 修复问题2）：
  // 会话 ID、聊天区内容、记录面板全部清空，会话历史按新身份重新加载
  sessionId = null;
  localStorage.removeItem('poc_session');
  chat.innerHTML = '';
  renderWelcome();
  panel.classList.remove('open');
  hideLogin();
  resetPendingState();
  checkHealth();
  refreshPendingTasks();
}
async function doLogin() {
  const u = document.getElementById('loginUser').value.trim();
  const p = document.getElementById('loginPass').value;
  const err = document.getElementById('loginErr');
  if (!u || !p) { err.textContent = '请输入用户名和密码'; return; }
  const btn = document.getElementById('loginBtn');
  btn.disabled = true; err.textContent = '';
  try {
    const r = await apiFetch('/api/auth/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: u, password: p })
    });
    if (!r.ok) { err.textContent = r.status === 401 ? '用户名或密码错误' : '登录失败（' + r.status + '）'; return; }
    const d = await r.json();
    document.getElementById('loginPass').value = '';
    useCredential('');   // 登录态在 HttpOnly Cookie（响应 token 不再由前端持有）
  } catch (e) { err.textContent = '网络错误，请稍后再试'; }
  finally { btn.disabled = false; }
}
document.getElementById('loginBtn').onclick = doLogin;
document.getElementById('loginPass').onkeydown = e => { if (e.key === 'Enter') doLogin(); };
document.getElementById('keyBtn').onclick = () => {
  const v = document.getElementById('loginKey').value.trim();
  if (v) useCredential(v);
};
document.getElementById('logoutBtn').onclick = async () => {
  try { await apiFetch('/api/auth/logout', { method: 'POST', headers: authHdr() }); } catch (e) { /* 离线也继续本地注销 */ }
  hasIdentity = false;   // 登录框回到不可关闭的未登录态
  userId = 'anonymous';
  try { localStorage.removeItem('poc_user'); } catch (e) {}
  renderUserBadge();
  showLogin('已注销，请重新登录');
};
function renderUserBadge() {
  // 头像 + 用户名 + 次要信息（角色/登录态）；窄屏 CSS 隐藏次要信息（v0.23.1）
  const m = userId.match(/^(.*?)（(.*?)）$/);
  const name = m ? m[1] : userId;
  const role = m ? m[2] : '';
  userBadge.innerHTML = '<span class="ub-avatar">' + escHtml(name.slice(0, 1)) + '</span>' +
    '<span class="ub-name">' + escHtml(name) + '</span>' +
    (role ? '<span class="ub-role">（' + escHtml(role) + '）</span>' : '') +
    (authMode ? '<span class="ub-state">已登录</span>' : '');
}
function escHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;',
    '"': '&quot;', "'": '&#39;' }[c]));
}
renderUserBadge();
// ---- 用户菜单（v0.17.29 修复问题1）：独立小卡片，不再复用登录遮罩——
// 否则 health 每 5s 轮询的 hideLogin() 会把弹出窗口自动关闭
const userMenu = document.getElementById('userMenu');
userBadge.onclick = () => {
  if (authMode) {
    document.getElementById('umIdentity').textContent = userId;
    userMenu.classList.toggle('open');
    return;
  }
  const v = prompt('输入用户标识（用于按用户统计 token 消耗）：', userId);
  if (v && v.trim()) {
    userId = v.trim().slice(0, 64);
    localStorage.setItem('poc_user', userId);
    renderUserBadge();
  }
};
document.addEventListener('click', e => {
  if (userMenu.classList.contains('open')
      && !userMenu.contains(e.target) && !userBadge.contains(e.target)) {
    userMenu.classList.remove('open');
  }
});
// 切换账号 / 注销：切换保留原凭据（可点窗外取消）；注销清本地凭据并失效 pat- 令牌
async function dropCredential(msg) {
  userMenu.classList.remove('open');
  // pat- 登录态在 HttpOnly Cookie，注销须请求服务端清 Cookie；
  // pak- Key 无服务端会话（服务端 logout 对非 pat- 令牌自然 no-op）
  try { await apiFetch('/api/auth/logout', { method: 'POST', headers: authHdr() }); } catch (e) {}
  hasIdentity = false;   // 凭据已清除，登录框必须回到不可关闭的未登录态
  auth.apiKey = '';
  userId = 'anonymous';
  try { localStorage.removeItem('poc_user'); } catch (e) {}
  renderUserBadge();
  resetPendingState();
  showLogin(msg);
}
document.getElementById('umSwitch').onclick = () => {
  userMenu.classList.remove('open');
  showLogin('');   // 保留原凭据，取消切换可点窗外/Esc
};
document.getElementById('umLogout').onclick = () => dropCredential('已注销，请重新登录');

// 毫秒口径统一展示（6.8 墙钟/模型耗时）：≥1 秒用秒，保留 1 位
function fmtDur(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n < 0) return '—';
  return n >= 1000 ? (n / 1000).toFixed(1) + ' 秒' : Math.round(n) + ' 毫秒';
}

function addUsageNote(usage) {
  const run = (usage && usage.run) || {};
  const sess = (usage && usage.session) || {};
  if (!run.total_tokens) return;  // 提供方未返回 usage 时不展示
  // 6.8：模型耗时（各次调用之和）与端到端等待并列；墙钟未记录时如实写
  // 「未观测」，绝不写 0 冒充瞬时完成
  const wall = (run.wall_ms === null || run.wall_ms === undefined)
    ? '端到端等待未观测' : `端到端等待 ${fmtDur(run.wall_ms)}`;
  const div = document.createElement('div');
  div.className = 'usage-note';
  div.textContent = `🔢 本次 ${run.total_tokens.toLocaleString()} tokens`
    + `（输入 ${run.prompt_tokens.toLocaleString()} / 输出 ${run.completion_tokens.toLocaleString()}）`
    + ` · 模型耗时 ${fmtDur(run.duration_ms)} · ${wall}`
    + (sess.total_tokens ? ` · 本会话累计 ${sess.total_tokens.toLocaleString()}` : '');
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
}

let serverOnline = false;

// ---- 空会话欢迎卡（非技术用户引导：示例问题点击即发送）----
const SAMPLES = [
  '查询公司知识库中的制度规定，并附上原文出处',
  '读取这份制度文档，生成可执行的流程草稿并完成质量检查',
  '让多个角色协同完成一次业务调研，并汇总分歧与结论',
  '记住我的工作偏好，在后续会话中自动带入',
  '从能力市场安装适合当前岗位的能力包，并协助我完成当前工作任务',
  '通过企业连接器，在授权范围内与业务系统智能协同，完成业务操作并回写结果'
];
function renderWelcome() {
  if (chat.children.length) return;
  const w = document.createElement('div');
  w.className = 'welcome'; w.id = 'welcome';
  const eyebrow = document.createElement('div');
  eyebrow.className = 'w-eyebrow'; eyebrow.textContent = 'PRIVATE AGENT PLATFORM';
  const h = document.createElement('h3'); h.textContent = '让企业知识与流程，在对话中处理';
  const p = document.createElement('p');
  p.textContent = 'PAP 将企业知识、跨会话记忆、多角色协同与可执行流程汇聚于私有化工作台。查证有原文出处，流程从制度文档生成，敏感操作审批留痕，能力包扩展业务能力，连接器打通企业业务系统，数据与模型始终留在企业边界内，围绕 PAP 形成企业原生数智化生态，支撑企业数智化持续演进。';
  const grid = document.createElement('div');
  grid.className = 'w-grid';
  for (const s of SAMPLES) {
    const b = document.createElement('button');
    b.className = 'w-try'; b.textContent = s;
    b.onclick = () => { input.value = s; send(); };
    grid.appendChild(b);
  }
  const note = document.createElement('div');
  note.className = 'w-note'; note.textContent = '私有化部署 · 数据留在内网 · 权限按账号隔离 · 敏感操作审批与审计全程留痕 · PC / 移动端功能同步';
  w.append(eyebrow, h, p, grid, note);
  chat.appendChild(w);
}
function removeWelcome() { const w = document.getElementById('welcome'); if (w) w.remove(); }

async function checkHealth() {
  const status = document.getElementById('statusBadge');
  try {
    const r = await apiFetch('/api/health', { cache: 'no-store', headers: authHdr() });
    if (!r.ok) throw new Error(r.status);
    const h = await r.json();
    // 认证模式但未持有效 Key：health 只回 {status, auth_enabled}，引导输入 Key
    if (h.auth_enabled && !h.identity) {
      authMode = true;
      hasIdentity = false;
      userId = 'anonymous';
      try { localStorage.removeItem('poc_user'); } catch (e) {}
      renderUserBadge();
      serverOnline = false;
      document.getElementById('consoleBtn').style.display = 'none';
      status.textContent = '需要登录';
      status.className = 'badge offline';
      sendBtn.disabled = true;
      input.disabled = true;
      // 登录框已打开时不重复弹（否则 health 每 5s 轮询一次就抢一次焦点、
      // 清一次错误提示——用户正输密码时焦点被跳回用户名框）
      if (!auth.apiKey) {
        if (!loginMask.classList.contains('open')) setTimeout(() => showLogin(), 300);
      }
      else {
        // pak- Key 失效：仅清内存（Key 不落任何存储），重新输入
        auth.apiKey = '';
        if (!loginMask.classList.contains('open')) {
          setTimeout(() => showLogin('凭据无效、已吊销或已过期，请重新登录'), 300);
        } else { hasIdentity = false; }
      }
      return;
    }
    if (h.auth_enabled && h.identity) {
      authMode = true;
      hasIdentity = true;
      // 切换账号模式（登录框带 switch 标记）不自动关——用户正在挑选是否切换
      if (!loginMask.dataset.switch) hideLogin();
      userId = h.identity.username + '（' + h.identity.role + '）';
      try { localStorage.setItem('poc_user', userId); } catch (e) {}
      renderUserBadge();
      // 控制台入口：admin 全量管理；user 也有「记忆管理」页签（v0.20.0，PLAN 8.1）
      document.getElementById('consoleBtn').style.display =
        (h.identity.role === 'admin' || h.identity.role === 'user') ? '' : 'none';
    }
    serverOnline = true;
    // 状态灯与模型信息合并为一个徽章（方案 B）：正常=绿点+模型名/演示模式
    status.innerHTML = h.mode === 'mock' ? '演示模式'
      : '已连接 <span class="sb-model">' + escHtml(h.model) + '</span>';
    status.className = 'badge online';
    const obs = document.getElementById('obsBadge');
    if (h.langfuse_connected) { obs.textContent = '📊 Langfuse 已连接'; obs.className = 'badge online'; }
    else if (h.langfuse_enabled) { obs.textContent = '📊 Langfuse 不可达（观测停用）'; obs.className = 'badge offline'; }
    else { obs.textContent = '📊 观测未启用'; obs.className = 'badge'; }
    document.getElementById('toolBadge').textContent = '工具: ' + (h.tools.join(', ') || '无');
    sendBtn.disabled = false;
    input.disabled = false;
  } catch (e) {
    serverOnline = false;
    status.textContent = '服务离线，每 5 秒自动重连';
    status.className = 'badge offline';
    sendBtn.disabled = true;
    input.disabled = true;
  }
}

document.getElementById('consoleBtn').onclick = () => { location.href = '/console'; };

checkHealth();
setInterval(checkHealth, 5000);

// 只把真实文件渲染成下载链接：排除 /api/files/ 后为空、占位符（<文件名>）
// 与无扩展名的片段，避免生成点开就 400 的假链接
function isDownloadUrl(url) {
  const name = String(url).split('/').pop() || '';
  if (!name || /[<>{}]/.test(name)) return false;
  return /\.[A-Za-z0-9]{1,8}$/.test(name);
}

// 下载链接（/api/files/xxx）渲染为可点击元素：认证模式下 <a href> 不带
// Bearer 头会 401，故点击时带凭据 fetch 后以 blob 触发浏览器下载。
// 注意排除模型常用来包裹的反引号/星号，否则尾部符号混入 URL 会被服务端 400
function renderFileLinks(div, text) {
  const parts = String(text).split(/(\/api\/files\/[^\s，。；、)」』）`*"'（(]+)/);
  if (parts.length > 1) {
    for (const p of parts) {
      if (/^\/api\/files\//.test(p) && isDownloadUrl(p)) {
        const a = document.createElement('a');
        a.href = p;
        a.textContent = '📎 ' + p.split('/').pop();
        a.title = '点击下载';
        a.onclick = (e) => { e.preventDefault(); downloadFile(p); };
        div.appendChild(a);
      } else if (p) {
        div.appendChild(document.createTextNode(p));
      }
    }
  } else {
    div.textContent = text;
  }
}

function addMsg(role, text, citations, uiCards) {
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  renderFileLinks(div, text);
  if (citations && citations.length) renderCitations(div, citations);
  if (uiCards && uiCards.length) renderUiCards(div, uiCards, submitCardForm);
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}

// ---- 知识库出处卡片（v0.17.25，PLAN 2.2）----
// citations 由服务端解析工具输出的结构化块后经独立 SSE 事件直推（数据不经
// 模型转写，链接参数可信），并随 assistant 消息持久化——历史回放同样渲染。
function citeUrl(c) {
  const p = new URLSearchParams({
    kb: c.kb || '', doc: c.doc || '', kind: c.kind || 'line',
    a: c.a || 1, b: c.b || c.a || 1
  });
  if (c.sheet) p.set('sheet', c.sheet);
  return '/api/kb/source?' + p.toString();
}

function renderCitations(msgDiv, cites) {
  // 同轮多次工具调用的出处合并去重（库+文档+章节+锚点相同视为一条）
  const items = [];
  const seen = new Set();
  for (const c of (cites || [])) {
    const key = [c.kb, c.doc, c.heading, c.a, c.b, c.sheet].join('|');
    if (seen.has(key)) continue;
    seen.add(key);
    items.push(c);
  }
  if (!items.length) return;
  const card = document.createElement('details');
  card.className = 'kb-card';
  const summary = document.createElement('summary');
  summary.textContent = '📚 出处 · ' + items.length + ' 条（点击展开定位原文）';
  card.appendChild(summary);
  for (const c of items) {
    const row = document.createElement(c.a ? 'a' : 'div');
    row.className = 'kb-cite' + (c.a ? '' : ' noanchor');
    row.textContent = '📄 ' + (c.label || ((c.doc || '') + ' · ' + (c.heading || '')))
      + (c.a ? '' : '（无锚点）');
    if (c.a) {
      row.href = citeUrl(c);
      row.target = '_blank';
      row.rel = 'noopener';
      row.title = '在新标签页打开原文定位';
    }
    card.appendChild(row);
  }
  msgDiv.appendChild(card);
}

async function downloadFile(path) {
  try {
    const r = await apiFetch(path, { cache: 'no-store', headers: authHdr() });
    if (r.status === 401) { showLogin('登录已过期，请重新登录后再下载'); return; }
    if (!r.ok) {
      let reason = '';
      try {
        const j = await r.json();
        reason = typeof j.error === 'string' ? j.error
               : typeof j.detail === 'string' ? j.detail
               : Array.isArray(j.detail) ? j.detail.map(d => d.msg || '').join('；')
               : '';
      } catch (_) { /* 非 JSON 响应，退回只显示状态码 */ }
      addMsg('assistant', `⚠️ 下载失败（HTTP ${r.status}）${reason ? '：' + reason : ''}`);
      return;
    }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = path.split('/').pop();
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (e) {
    addMsg('assistant', '⚠️ 下载失败：网络错误');
  }
}

// 工具生成文件后的下载卡（不依赖模型在回答里复述链接）
function addFileCard(url) {
  if (!isDownloadUrl(url)) return null;
  let name = url.split('/').pop() || '下载文件';
  try { name = decodeURIComponent(name); } catch (_) { /* 保留原始名 */ }
  const card = document.createElement('div');
  card.className = 'file-card';
  const icon = document.createElement('span');
  icon.textContent = '📄';
  const label = document.createElement('span');
  label.className = 'file-name';
  label.textContent = name;
  label.title = name;
  const link = document.createElement('a');
  link.href = url;
  link.textContent = '下载';
  link.title = '点击下载';
  link.onclick = (e) => { e.preventDefault(); downloadFile(url); };
  card.append(icon, label, link);
  chat.appendChild(card);
  chat.scrollTop = chat.scrollHeight;
  return card;
}

function addToolChip(ev, host) {
  const div = document.createElement('div');
  div.className = 'tool-chip';
  div.textContent = ev.status === 'start'
    ? `⏳ 正在处理：${ev.name}…`
    : `✅ ${ev.name} 完成`;
  // 4.3：草稿生成成功后不展开长摘要——确认卡经只读端点取完整草稿渲染；
  // 失败结果没有 draft_id，仍按普通 chip 展示错误摘要
  const draftMatch = ev.status === 'end' && ev.name === 'draft_orchestration_from_doc'
    ? DRAFT_ID_RE.exec(String(ev.result || '')) : null;
  if (ev.result && !draftMatch) {
    // 返回摘要默认截断预览（长结果不刷屏），点击展开/收起完整内容——
    // 「技能已更新：<完整路径>」这类末尾带关键信息的结果不再被截没
    const span = document.createElement('span');
    span.className = 'result';
    // 下载链接已由对话中的链接/文件卡承载，工具块内不再重复展示
    const result = String(ev.result).replace(/\s*下载链接：\s*\/api\/files\/[^\s]+/g, '');
    const full = ' → ' + result;
    let expanded = false;
    const render = () => {
      span.textContent = expanded ? full
        : full.slice(0, 161) + (full.length > 161 ? ' …' : '');
    };
    render();
    span.title = '点击展开/收起完整返回';
    span.style.cursor = 'pointer';
    span.onclick = () => { expanded = !expanded; render(); };
    div.appendChild(span);
  }
  (host || chat).appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  if (draftMatch) addDraftCard(draftMatch[0]);
}

function addApprovalCard(ev) {
  const div = document.createElement('div');
  div.className = 'approval-card';
  const title = document.createElement('div');
  title.className = 'title';
  title.textContent = '⚠️ 危险操作审批';
  const d1 = document.createElement('div');
  d1.className = 'detail';
  d1.innerHTML = '工具：<code></code>';
  d1.querySelector('code').textContent = ev.tool;
  const d2 = document.createElement('div');
  d2.className = 'detail';
  d2.innerHTML = '参数：<code></code>';
  d2.querySelector('code').textContent = JSON.stringify(ev.args);
  const btns = document.createElement('div');
  btns.className = 'btns';
  const okBtn = document.createElement('button');
  okBtn.className = 'approve-btn';
  okBtn.textContent = '批准';
  const noBtn = document.createElement('button');
  noBtn.className = 'reject-btn';
  noBtn.textContent = '拒绝';
  const status = document.createElement('span');
  status.className = 'approval-status';
  const submit = async (approve) => {
    okBtn.disabled = noBtn.disabled = true;
    status.textContent = '提交中…';
    try {
      const r = await apiFetch('/api/approve', {
        method: 'POST',
        headers: authHdr({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ approval_id: ev.approval_id, approve })
      });
      const d = await r.json();
      status.textContent = d.ok
        ? (approve ? '已批准 ✓，系统将自动继续执行' : '已拒绝 ✗')
        : (d.error === 'forbidden' ? '无权限决议该审批（需 approver/admin）'
           : '审批已失效（可能已超时）');
    } catch (e) {
      status.textContent = '提交失败: ' + e.message;
    }
  };
  okBtn.onclick = () => submit(true);
  noBtn.onclick = () => submit(false);
  btns.append(okBtn, noBtn, status);
  div.append(title, d1, d2, btns);
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
}

// ---------------------------------------------------------------- 4.3 流程草稿确认卡
// 工具返回只作摘要；卡片一律经只读端点 GET /api/orchestration-drafts/{id}
// 取完整草稿（spec §2.6 P1-3）。YAML 与生成说明来自模型与不可信文档，
// 一律用 textContent 写入，禁止 innerHTML（防 HTML 注入）。
const DRAFT_ID_RE = /drf-[0-9a-f]{12}/;
const DRAFT_YAML_MAX_LINES = 40;

function draftNode(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined && text !== null) el.textContent = text;
  return el;
}

function draftDetailRow(label, value) {
  const row = draftNode('div', 'detail', label + '：');
  row.appendChild(draftNode('code', '', value || ''));
  return row;
}

function addDraftCard(draftId) {
  const card = draftNode('article', 'draft-card');
  card.dataset.draftId = draftId;
  const head = draftNode('div', 'draft-head');
  head.append(draftNode('span', 'draft-title', '流程草稿'),
              draftNode('span', 'chip warn', '读取中…'));
  const status = draftNode('div', 'status-line warn', '正在读取草稿详情…');
  status.dataset.role = 'draft-status';
  card.append(head, status);
  chat.appendChild(card);
  chat.scrollTop = chat.scrollHeight;
  apiFetch('/api/orchestration-drafts/' + encodeURIComponent(draftId),
        { cache: 'no-store', headers: authHdr() })
    .then(r => {
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    })
    .then(d => renderDraftCard(card, d.draft || d))
    .catch(e => {
      card.classList.add('is-error');
      const chip = card.querySelector('.draft-head .chip');
      chip.className = 'chip err';
      chip.textContent = e.message === '404' ? '404' : '加载失败';
      status.className = 'status-line err';
      status.textContent = e.message === '404'
        ? '草稿不存在或无权访问。请确认链接来自你自己的草稿。'
        : '读取草稿详情失败，请稍后重试。';
    });
}

function formatDraftTime(ts) {
  if (!ts) return '';
  const d = new Date(Number(ts) * 1000);
  return isNaN(d.getTime()) ? '' : d.toLocaleString();
}

function renderDraftCard(card, draft) {
  const status = String(draft.status || 'pending');
  const isGlobal = !!draft.is_global;
  card.className = 'draft-card'
    + (status === 'confirmed' ? ' is-confirmed' : '')
    + (status === 'discarded' ? ' is-discarded' : '')
    + (isGlobal ? ' is-global' : '');
  card.textContent = '';

  const head = draftNode('div', 'draft-head');
  head.appendChild(draftNode('span', 'draft-title',
                             draft.definition_name || '流程草稿'));
  head.appendChild(draftNode('span',
    'chip ' + (status === 'confirmed' ? 'ok' : status === 'discarded' ? '' : 'warn'),
    status === 'confirmed' ? '已启用' : status === 'discarded' ? '已丢弃' : '待确认'));
  if (isGlobal) head.appendChild(draftNode('span', 'chip info', 'global'));
  card.appendChild(head);

  if (draft.source_path) card.appendChild(draftDetailRow('来源文档', draft.source_path));
  card.appendChild(draftDetailRow('draft_id', draft.draft_id));

  const roles = Array.isArray(draft.role_tools) ? draft.role_tools : [];
  const summary = draftNode('div', 'summary-row');
  const stat = (n, unit) => {
    const s = draftNode('span', 'stat');
    s.appendChild(draftNode('b', '', String(n)));
    s.appendChild(document.createTextNode(' ' + unit));
    return s;
  };
  summary.appendChild(stat(draft.role_count || roles.length, '角色'));
  summary.appendChild(stat(draft.tool_ref_count || 0, '个工具引用'));
  summary.appendChild(stat(draft.step_count || 0, '步骤'));
  const checkStat = draftNode('span', 'stat', '校验：');
  const okCheck = (draft.validation || {}).status === 'ok';
  const checkVal = draftNode('b', '', okCheck ? '通过' : '未通过');
  checkVal.style.color = okCheck ? 'var(--success)' : 'var(--danger)';
  checkStat.appendChild(checkVal);
  summary.appendChild(checkStat);
  card.appendChild(summary);

  if (draft.generation_notes) {
    card.appendChild(draftNode('div', 'detail', '生成说明：' + draft.generation_notes));
  }

  // YAML 预览：只渲染前 40 行，超出提示完整内容见详情（不影响校验与落盘）
  const lines = String(draft.yaml || '').split('\n');
  const box = draftNode('details', 'yaml-box');
  box.appendChild(draftNode('summary', '', '查看 YAML（默认收起，纯文本渲染）'));
  const pre = draftNode('pre');
  pre.textContent = lines.slice(0, DRAFT_YAML_MAX_LINES).join('\n');
  box.appendChild(pre);
  if (lines.length > DRAFT_YAML_MAX_LINES) {
    box.appendChild(draftNode('div', 'yaml-note',
      'YAML 超过展示上限（仅显示前 ' + DRAFT_YAML_MAX_LINES + ' 行）· 完整内容见详情'));
  }
  card.appendChild(box);

  let explainNote = null;
  const status_el = draftNode('div', 'status-line');
  status_el.dataset.role = 'draft-status';
  const btns = draftNode('div', 'btns');
  if (isGlobal) {
    // global 草稿不能在卡片内直批：置灰并提示走标准审批卡
    const locked = draftNode('button', 'btn-locked', '需提交审批');
    locked.type = 'button';
    locked.setAttribute('aria-disabled', 'true');
    explainNote = draftNode('div', 'explain-note',
      'global 草稿不能由本人在草稿卡内确认。请让模型调用 confirm_orchestration_draft '
      + '提交审批，由至少两名 admin/approver 在标准审批卡中决议；发起者不得自批。');
    explainNote.hidden = true;
    locked.onclick = () => { explainNote.hidden = false; };
    btns.appendChild(locked);
  } else if (status === 'pending' && (draft.can_confirm || draft.can_discard)) {
    if (draft.can_confirm) {
      const ok = draftNode('button', 'approve-btn', '确认启用');
      ok.type = 'button';
      ok.onclick = () => draftAction(card, draft, 'confirm', status_el);
      btns.appendChild(ok);
    }
    if (draft.can_discard) {
      const no = draftNode('button', 'reject-btn', '丢弃');
      no.type = 'button';
      no.onclick = () => draftAction(card, draft, 'discard', status_el);
      btns.appendChild(no);
    }
  } else if (status === 'pending') {
    // approver/admin 查看他人个人草稿：只读，不渲染确认/丢弃
    btns.appendChild(draftNode('span', 'chip', '只读'));
  }
  const detailBtn = draftNode('button', 'ghost-btn', '查看详情');
  detailBtn.type = 'button';
  detailBtn.onclick = () => toggleDraftDetail(card, draft);
  btns.appendChild(detailBtn);
  card.appendChild(btns);
  if (explainNote) card.appendChild(explainNote);

  card.appendChild(status_el);

  if (status === 'confirmed') {
    card.appendChild(draftNode('div', 'result-line',
      '已启用：目标定义 ' + (draft.definition_name || '') + '，可经运行工具触发。'));
  } else if (status === 'discarded') {
    card.appendChild(draftNode('div', 'result-line neutral',
      '草稿资产已清理；可用定义目录未发生变化。'));
  }
}

function addKv(dl, key, value) {
  dl.appendChild(draftNode('dt', '', key));
  dl.appendChild(draftNode('dd', '', value || ''));
}

function buildDraftDetail(draft) {
  const panel = draftNode('div', 'detail-panel');
  const body = draftNode('div', 'detail-body');
  const grid = draftNode('div', 'detail-grid');

  const left = draftNode('div', 'detail-block');
  left.appendChild(draftNode('h4', '', '完整 YAML（textContent）'));
  const pre = draftNode('pre', 'detail-pre');
  pre.textContent = String(draft.yaml || '');
  left.appendChild(pre);
  grid.appendChild(left);

  const right = draftNode('div');
  const roles = Array.isArray(draft.role_tools) ? draft.role_tools : [];

  const mBlock = draftNode('div', 'detail-block');
  mBlock.style.marginBottom = '14px';
  mBlock.appendChild(draftNode('h4', '', '角色 × 工具矩阵'));
  const tools = [];
  roles.forEach(r => (r.tools || []).forEach(t => {
    if (tools.indexOf(t) < 0) tools.push(t);
  }));
  const table = draftNode('table', 'matrix');
  const thead = draftNode('thead');
  const htr = draftNode('tr');
  htr.appendChild(draftNode('th', '', '角色'));
  tools.forEach(t => htr.appendChild(draftNode('th', '', t)));
  thead.appendChild(htr);
  table.appendChild(thead);
  const tbody = draftNode('tbody');
  roles.forEach(r => {
    const tr = draftNode('tr');
    const id = r.id || '';
    tr.appendChild(draftNode('td', '', r.name ? id + '（' + r.name + '）' : id));
    tools.forEach(t => {
      const has = (r.tools || []).indexOf(t) >= 0;
      tr.appendChild(draftNode('td', has ? 'yes' : 'no', has ? '✓' : '·'));
    });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  mBlock.appendChild(table);
  right.appendChild(mBlock);

  const kvBlock = draftNode('div', 'detail-block');
  kvBlock.style.marginBottom = '14px';
  kvBlock.appendChild(draftNode('h4', '', '来源与哈希（磁盘字节）'));
  const dl = draftNode('dl', 'kv');
  addKv(dl, 'source_path', draft.source_path);
  addKv(dl, 'source_chars', String(draft.source_chars || 0));
  addKv(dl, 'source_sha256', draft.source_sha256);
  addKv(dl, 'definition_hash', draft.definition_hash);
  addKv(dl, 'created_at', formatDraftTime(draft.created_at));
  if (draft.confirmed_at) {
    addKv(dl, 'confirmed_at', formatDraftTime(draft.confirmed_at));
  }
  kvBlock.appendChild(dl);
  right.appendChild(kvBlock);

  const cBlock = draftNode('div', 'detail-block');
  cBlock.appendChild(draftNode('h4', '', '校验明细'));
  const list = draftNode('div', 'check-list');
  const ok = (draft.validation || {}).status === 'ok';
  [
    'structure schema 校验：' + (ok ? '通过（5.1 定义契约）' : '未通过'),
    '工具白名单：role.tools ⊆ visible_tool_names ∩ DRAFT_TOOL_ALLOWLIST',
    '角色 ' + (draft.role_count || roles.length) + ' / 8，步骤 '
      + (draft.step_count || 0) + ' / 8，prompt 均未超限',
    '未生成任何 .py 文件，也未调用 create_custom_tool',
    '定义哈希按磁盘字节记录，确认时复校验；来源与定义均核对哈希后才落盘',
  ].forEach(text => {
    const c = draftNode('div', 'check');
    c.append(draftNode('span', 'tick', '✓'), draftNode('span', '', text));
    list.appendChild(c);
  });
  cBlock.appendChild(list);
  right.appendChild(cBlock);

  grid.appendChild(right);
  body.appendChild(grid);
  panel.appendChild(body);
  return panel;
}

function toggleDraftDetail(card, draft) {
  const existing = card.querySelector('.detail-panel');
  if (existing) { existing.remove(); return; }
  card.appendChild(buildDraftDetail(draft));
  chat.scrollTop = chat.scrollHeight;
}


async function draftAction(card, draft, action, statusEl) {
  const btns = card.querySelector('.btns');
  if (btns) btns.querySelectorAll('button').forEach(b => { b.disabled = true; });
  const btn = btns && btns.querySelector(action === 'confirm' ? '.approve-btn' : '.reject-btn');
  const idleLabel = action === 'confirm' ? '确认启用' : '丢弃';
  if (btn) {
    btn.textContent = '';
    btn.appendChild(draftNode('span', 'btn-loading'));
    btn.appendChild(document.createTextNode(action === 'confirm' ? '确认中…' : '丢弃中…'));
  }
  const restore = () => {
    if (btn) btn.textContent = idleLabel;
    if (btns) btns.querySelectorAll('button').forEach(b => { b.disabled = false; });
  };
  statusEl.className = 'status-line warn';
  statusEl.textContent = action === 'confirm'
    ? '已提交确认请求，等待服务端处理…' : '正在丢弃草稿…';
  let resp;
  let data = {};
  try {
    resp = await apiFetch('/api/orchestration-drafts/'
      + encodeURIComponent(draft.draft_id) + '/' + action,
      { method: 'POST', headers: authHdr() });
    data = await resp.json().catch(() => ({}));
  } catch (e) {
    statusEl.className = 'status-line err';
    statusEl.textContent = '请求失败：网络错误';
    restore();
    return;
  }
  if (!resp.ok) {
    statusEl.className = 'status-line err';
    statusEl.textContent = draftErrorText(data, resp.status);
    restore();
    return;
  }
  if (btns) btns.remove();
  statusEl.className = 'status-line ok';
  statusEl.textContent = '';
  const chip = card.querySelector('.draft-head .chip');
  if (action === 'confirm') {
    card.classList.add('is-confirmed');
    if (chip) { chip.className = 'chip ok'; chip.textContent = '已启用'; }
    card.appendChild(draftNode('div', 'result-line',
      '已启用：目标定义 ' + (data.definition_name || draft.definition_name)
      + (data.already_confirmed ? '（此前已确认，幂等返回）' : '') + '。'));
  } else {
    card.classList.add('is-discarded');
    if (chip) { chip.className = 'chip'; chip.textContent = '已丢弃'; }
    card.appendChild(draftNode('div', 'result-line neutral',
      data.previous_status === 'confirmed'
        ? '草稿资产已清理；已启用定义不受影响。'
        : '草稿已丢弃；可用定义目录未发生变化。'));
  }
}

// 表单提交作为普通用户消息回流对话；当前正忙时填回输入框并交由用户手动发送
function submitCardForm(text) {
  if (sendBtn.disabled) { input.value = text; return false; }
  input.value = text;
  send();
  return true;
}

async function send() {
  const text = input.value.trim();
  if (!text) return;
  if (!serverOnline) {
    addMsg('assistant', '⚠️ 后端服务当前离线，正在自动重连，恢复后即可发送。');
    checkHealth();
    return;
  }
  input.value = '';
  autoGrow();                // 程序化清空不触发 input 事件，手动复位高度
  removeWelcome();
  sendBtn.disabled = true;
  input.disabled = true;     // 流式期间禁输入：对话本质串行，防并发插队
  attachBtn.disabled = true;
  addMsg('user', text);
  let bubble = null;  // 延迟到首个 token 再创建，保证工具调用标签显示在回答之前
  const turnBubbles = [];   // 本轮所有回答气泡（工具/思考会把回答拆段）
  const getBubble = () => {
    if (!bubble) {
      bubble = addMsg('assistant', '');
      turnBubbles.push(bubble);
    }
    return bubble;
  };
  const fileCards = new Map();   // 本轮生成文件下载卡：url -> 元素（防重复/按需移除）
  let toolTrace = null;        // 🔧 工具调用折叠块：默认收起，按实际发生顺序插入
  let toolTraceBody = null;
  let toolTraceSummary = null;
  let toolCalls = 0;
  let toolTraceClosed = false;
  const renderToolSummary = (running) => {
    if (!toolTraceSummary) return;
    toolTraceSummary.textContent = `🔧 工具调用 ${toolCalls} 次`
      + (running ? ' · 进行中…' : '') + '（点击展开）';
  };
  const startToolTrace = () => {
    toolTrace = document.createElement('details');
    toolTrace.className = 'tool-trace';
    toolTraceSummary = document.createElement('summary');
    toolTraceBody = document.createElement('div');
    toolTraceBody.className = 'tool-trace-body';
    toolTrace.append(toolTraceSummary, toolTraceBody);
    chat.appendChild(toolTrace);   // 追加到当前时序位置
    toolCalls = 0;
    toolTraceClosed = false;
    return toolTraceBody;
  };
  const closeToolTrace = () => {
    if (!toolTrace || toolTraceClosed) return;
    renderToolSummary(false);
    toolTraceClosed = true;
  };
  let streamCites = [];  // 本轮出处（citations 事件累积，流结束挂到回答气泡下）
  let streamCards = [];  // 本轮生成式卡片（ui_card 事件累积，流结束统一挂载）
  let progressEl = null;  // 本轮工作流进度状态行（v0.17.46，PLAN 4.1，原地更新）
  let thinkEl = null;   // 💭 思考过程折叠块（推理模型返回 reasoning_content 时出现）
  let thinkBody = null;
  const closeThink = () => {
    if (thinkEl) {
      thinkEl.open = false;
      thinkEl.querySelector('summary').textContent = '💭 思考过程（点击展开）';
    }
  };

  try {
    const resp = await apiFetch('/api/chat', {
      method: 'POST',
      headers: authHdr({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ message: text, session_id: sessionId, user_id: userId })
    });
    if (!resp.ok || !resp.body) {
      let detail = '';
      try {
        const body = await resp.json();
        detail = body && body.message ? String(body.message) : '';
      } catch (_) { /* 非 JSON 响应 */ }
      throw new Error(detail || ('HTTP ' + resp.status));
    }
    for await (const ev of sseEvents(resp.body)) {
        if (ev.type === 'session') { sessionId = ev.session_id; localStorage.setItem('poc_session', sessionId); }
        else if (ev.type === 'reasoning') {
          if (!thinkEl) {
            thinkEl = document.createElement('details');
            thinkEl.className = 'think';
            thinkEl.open = true;   // 思考期间展开，回答开始后收起
            const s = document.createElement('summary');
            s.textContent = '💭 思考中…';
            thinkBody = document.createElement('div');
            thinkBody.className = 'think-body';
            thinkEl.appendChild(s);
            thinkEl.appendChild(thinkBody);
            chat.appendChild(thinkEl);
          }
          if (bubble) bubble = null;   // 思考发生在文本之后时，后续文本另起气泡
          thinkBody.textContent += ev.content;
          chat.scrollTop = chat.scrollHeight;
        }
        else if (ev.type === 'token') {
          closeThink();
          closeToolTrace();
          getBubble().textContent += ev.content;
          chat.scrollTop = chat.scrollHeight;
        }
        else if (ev.type === 'tool') {
          closeThink();
          if (!toolTrace || toolTraceClosed) startToolTrace();
          bubble = null;   // 工具之后的文本另起气泡，保持「文本→工具→文本」的真实顺序
          if (ev.status === 'start') toolCalls += 1;
          renderToolSummary(ev.status === 'start');
          addToolChip(ev, toolTraceBody);
          const file = ev.status === 'end'
            ? /\/api\/files\/[^\s，。；、)」』）`*"'（(]+/.exec(String(ev.result || '')) : null;
          if (file && !fileCards.has(file[0])) {
            const el = addFileCard(file[0]);
            if (el) fileCards.set(file[0], el);
          }
        }
        else if (ev.type === 'progress') {
          // 工作流步骤进度（v0.17.46，PLAN 4.1）：独立状态行原地更新；
          // 不提前创建回答气泡（首个 token 才创建，保证工具标签显示在回答之前）
          closeThink();
          if (!progressEl) {
            progressEl = document.createElement('div');
            progressEl.className = 'wf-progress';
            chat.appendChild(progressEl);
          }
          const label = { start: '开始', end: '完成', fail: '失败',
                          waiting: '等待人工处理', skipped: '跳过' }[ev.status] || ev.status;
          const icon = ev.status === 'end' ? '✓' : ev.status === 'fail' ? '✗' : '⚙';
          progressEl.textContent = `${icon} 步骤 ${ev.step_index}/${ev.total_steps} · ${ev.step} ${label}`;
          chat.scrollTop = chat.scrollHeight;
        }
        else if (ev.type === 'citations') { streamCites.push(...(ev.citations || [])); }
        else if (ev.type === 'ui_card') { if (ev.card) streamCards.push(ev.card); }
        else if (ev.type === 'approval_required') addApprovalCard(ev);
        else if (ev.type === 'approval_pending') {
          // v0.35.0 审批异步化：本轮挂起即结束，不再占着连接等审批人。
          // 决议后由后台 worker 恢复执行，结果直接写进会话历史。
          closeThink(); renderToolSummary(false);
          const note = document.createElement('div');
          note.className = 'wf-progress';
          note.textContent = '⏸ 已挂起等待审批：批准后系统会自动继续执行，可以关闭本页面';
          chat.appendChild(note);
          chat.scrollTop = chat.scrollHeight;
        }
        else if (ev.type === 'done') { closeThink(); renderToolSummary(false); addUsageNote(ev.usage); }
        else if (ev.type === 'error') { closeThink(); renderToolSummary(false); getBubble().textContent += '\n\n⚠️ ' + ev.content; }
    }
  } catch (e) {
    getBubble().textContent += '\n\n⚠️ 请求失败: ' + e.message + '（已切换到离线状态，自动重连中）';
    checkHealth();  // 立刻刷新状态灯
  }
  // 回答正文已经带链接时，撤掉工具旁的下载卡，避免同一文件出现两遍
  turnBubbles.forEach(b => {
    fileCards.forEach((el, url) => {
      if (b.textContent.includes(url)) {
        el.remove();
        fileCards.delete(url);
      }
    });
  });
  // 流式输出不经过 addMsg 的链接解析：结束后统一把 /api/files/xxx 变为下载链接
  turnBubbles.forEach(b => {
    const t = b.textContent;
    if (t.includes('/api/files/')) {
      b.textContent = '';
      renderFileLinks(b, t);
    }
  });
  if (streamCites.length) { renderCitations(getBubble(), streamCites); streamCites = []; }
  if (streamCards.length) { renderUiCards(getBubble(), streamCards, submitCardForm); streamCards = []; }
  sendBtn.disabled = !serverOnline;
  input.disabled = !serverOnline;      // 流式期间锁输入，防止并发消息插队
  attachBtn.disabled = !serverOnline;
  input.focus();
  refreshPendingTasks();   // 一轮对话可能完成或产生人工节点任务，刷新待办角标
}

sendBtn.onclick = send;
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
});

// ---------------------------------------------------------------- 文档上传（v0.17.7）

const attachBtn = document.getElementById('attach');
const fileInput = document.getElementById('fileInput');
attachBtn.onclick = () => fileInput.click();
fileInput.onchange = async () => {
  const f = fileInput.files[0];
  fileInput.value = '';          // 允许重复选择同一文件
  if (!f) return;
  if (!serverOnline) { addMsg('assistant', '⚠️ 后端服务当前离线，恢复后即可上传。'); return; }
  removeWelcome();
  attachBtn.disabled = true;
  attachBtn.textContent = '⏳';
  try {
    // 技能包 zip：服务端安全解包直接挂载为技能（目录型技能，含 references/ 等多文件）
    if (f.name.toLowerCase().endsWith('.zip')) { await uploadSkillPack(f); return; }
    // raw body 上传：文件名走查询参数，免 python-multipart 依赖
    const r = await apiFetch('/api/uploads?name=' + encodeURIComponent(f.name), {
      method: 'POST', headers: authHdr({ 'Content-Type': 'application/octet-stream' }), body: f
    });
    if (r.status === 401) { showLogin('登录已过期，请重新登录后再上传'); return; }
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { addMsg('assistant', '⚠️ 上传失败：' + (d.error || ('HTTP ' + r.status))); return; }
    addMsg('user', `＋ 已上传文档《${d.name}》（${d.chars.toLocaleString()} 字符）`);
    input.value = `我上传了文档《${d.name}》，请先阅读分析内容，告诉我基于它能做什么（分析/创建工具/创建技能/创建领域包均可）`;
    autoGrow();              // 填充长文本需同步调高输入框，避免单行截断
    input.focus();
  } catch (e) {
    addMsg('assistant', '⚠️ 上传失败：网络错误');
  } finally {
    attachBtn.disabled = false;
    attachBtn.textContent = '＋';
  }
};

async function uploadSkillPack(f) {
  const doUpload = (ow) => apiFetch('/api/skillpacks?overwrite=' + ow, {
    method: 'POST', headers: authHdr({ 'Content-Type': 'application/zip' }), body: f
  });
  try {
    let r = await doUpload(false);
    if (r.status === 401) { showLogin('登录已过期，请重新登录后再上传'); return; }
    if (r.status === 409) {   // 技能名冲突：确认后覆盖导入
      const c = await r.json().catch(() => ({}));
      if (!confirm(c.error + '\n\n是否用压缩包内容覆盖该技能？')) {
        addMsg('assistant', '⚠️ 已取消：' + (c.error || '技能已存在'));
        return;
      }
      r = await doUpload(true);
    }
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { addMsg('assistant', '⚠️ 技能包导入失败：' + (d.error || ('HTTP ' + r.status))); return; }
    addMsg('user', `📦 已导入技能包《${d.name}》（${d.files.length} 个文件）`);
    input.value = `技能包《${d.name}》已导入，请读取 skills/${d.name}/ 目录下的文件了解该技能内容，并用一两句话告诉我它的用途`;
    autoGrow();              // 同上：填充长文本需同步调高输入框
    input.focus();
  } catch (e) {
    addMsg('assistant', '⚠️ 技能包导入失败：网络错误');
  }
}

// ---------------------------------------------------------------- 会话历史恢复与记录面板


function addDivider(text) {
  const div = document.createElement('div');
  div.className = 'divider';
  div.textContent = text;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
}

// 页面加载时恢复上次会话的历史消息（记录存于服务端 SQLite，重启不丢）

function renderClaimPrompt(id) {
  removeWelcome();
  chat.innerHTML = '';
  const box = document.createElement('div');
  box.className = 'claim-prompt';
  const title = document.createElement('h3');
  title.textContent = '该会话尚未归属';
  const desc = document.createElement('p');
  desc.textContent = '这是一段尚未绑定账号的历史会话。确认是你的会话后，可认领到当前账号继续使用。';
  const btn = document.createElement('button');
  btn.textContent = '认领给我并恢复会话';
  btn.onclick = async () => {
    btn.disabled = true;
    const ok = await claimSession(id, { fromPrompt: true });
    if (!ok) btn.disabled = false;
  };
  box.append(title, desc, btn);
  chat.appendChild(box);
}

function renderUnavailablePrompt(id) {
  chat.innerHTML = '';
  const box = document.createElement('div');
  box.className = 'claim-prompt';
  const title = document.createElement('h3');
  title.textContent = '会话不可用';
  const desc = document.createElement('p');
  desc.textContent = `会话 ${id} 不存在或已被删除，无法恢复。已清理本地会话指针，可从会话面板选择其他会话。`;
  box.append(title, desc);
  chat.appendChild(box);
}

async function claimSession(rawId, opts) {
  const id = normalizeSessionId(rawId);
  if (!id) {
    addMsg('assistant', '⚠️ 请输入有效的会话 ID 或会话链接');
    return false;
  }
  try {
    const r = await apiFetch(`/api/sessions/${encodeURIComponent(id)}/claim`, {
      method: 'POST',
      headers: authHdr({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({})
    });
    if (r.status === 401) {
      showLogin('请先登录后再认领会话');
      return false;
    }
    if (r.status === 404) {
      if (sessionId === id) {
        sessionId = null;
        localStorage.removeItem('poc_session');
      }
      addMsg('assistant', '⚠️ 会话不存在、已被删除，或已被其他账号认领');
      return false;
    }
    if (r.status === 409) {
      if (sessionId === id) {
        sessionId = null;
        localStorage.removeItem('poc_session');
      }
      addMsg('assistant', '⚠️ 该会话已归属其他账号，无法重复认领');
      return false;
    }
    if (!r.ok) {
      addMsg('assistant', '⚠️ 认领失败（HTTP ' + r.status + '），可稍后重试');
      return false;
    }
    await r.json().catch(() => ({}));
    switchSession(id);
    addDivider(`会话 ${id} 已认领到当前账号`);
    return true;
  } catch (e) {
    addMsg('assistant', '⚠️ 认领失败：网络错误，可稍后重试');
    return false;
  }
}

async function loadHistory() {
  if (!sessionId) { renderWelcome(); return; }
  try {
    const r = await apiFetch(`/api/sessions/${sessionId}/history`, { cache: 'no-store', headers: authHdr() });
    if (r.status === 401) { renderWelcome(); return; }
    if (r.status === 403) { renderClaimPrompt(sessionId); return; }
    if (r.status === 404) {
      const gone = sessionId;
      sessionId = null;
      localStorage.removeItem('poc_session');
      renderUnavailablePrompt(gone);
      return;
    }
    if (!r.ok) { renderWelcome(); return; }
    const d = await r.json();
    const msgs = d.messages || [];
    if (!msgs.length) { renderWelcome(); return; }
    addDivider(`已恢复 ${msgs.length} 条历史消息（会话 ${sessionId}）`);
    for (const m of msgs) addMsg(m.role === 'user' ? 'user' : 'assistant', m.content, m.citations, m.ui_cards);
  } catch (e) { renderWelcome(); /* 历史恢复失败不影响正常使用 */ }
}
loadHistory().then(() => loadSessionNotifications());

// PLAN 8.4：加载会话通知（admin 查看/介入提示）
async function loadSessionNotifications() {
  if (!sessionId) return;
  try {
    const r = await apiFetch(`/api/sessions/${sessionId}/notifications`, {
      cache: 'no-store', headers: authHdr()
    });
    if (!r.ok) return;  // 403/404 忽略（非归属用户或无通知）
    const data = await r.json();
    if (!data.length) return;
    const latest = data[0];
    const banner = document.createElement('div');
    banner.className = 'admin-notification-banner';
    const esc = s => { const d = document.createElement('div'); d.textContent = s; return d.innerHTML; };
    banner.innerHTML = `
      <div class="notification-icon">🔔</div>
      <div class="notification-content">
        <div class="notification-title">管理员操作提醒</div>
        <div class="notification-text">
          <strong>${esc(latest.admin_id)}</strong> 于
          ${new Date(latest.created_at * 1000).toLocaleString('zh-CN', {
            month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
          })}
          ${latest.action === 'view' ? '查看' : '介入'}了此会话
          ${data.length > 1 ? `<span class="notification-count">（等 ${data.length} 条）</span>` : ''}
        </div>
      </div>
      <button type="button" class="notification-close" data-notif-read="${esc(String(latest.id))}" aria-label="关闭通知">
        ✕
      </button>
    `;
    const closeBtn = banner.querySelector('.notification-close');
    if (closeBtn) closeBtn.addEventListener('click', () => markNotificationRead(latest.id));
    // 插入到对话底部（输入框上方）
    const composer = document.querySelector('#composer');
    if (composer) {
      composer.parentNode.insertBefore(banner, composer);
    } else {
      const chatBox = document.querySelector('#chat') || document.body;
      chatBox.appendChild(banner);
    }
  } catch (e) { console.error('通知加载失败:', e); }
}
async function markNotificationRead(notifId) {
  try {
    const r = await apiFetch(`/api/sessions/${sessionId}/notifications/${notifId}/read`, {
      method: 'POST', headers: authHdr()
    });
    if (r.ok) {
      document.querySelectorAll('.admin-notification-banner').forEach(el => el.remove());
    }
  } catch (e) { console.error('标记已读失败:', e); }
}

// 页面加载时检查是否有遗留的待审批（如刷新前未决议），有则在对话区提醒去面板处理
async function checkPendingApprovals() {
  try {
    const r = await apiFetch('/api/approvals', { cache: 'no-store', headers: authHdr() });
    if (!r.ok) return;
    const d = await r.json();
    const n = (d.approvals || []).filter(a => a.status === 'pending').length;
    if (n > 0) addDivider(`有 ${n} 条操作待你确认，点右上角「☰ 记录」处理`);
  } catch (e) { /* 提醒失败不影响正常使用 */ }
}
checkPendingApprovals();

// 人工节点待办角标：登录/切换身份后立即刷新，并保留 15s 轮询兜底
function resetPendingState() {
  window.__knownTaskIds = new Set();
  setPendingBadge(0);
}
function setPendingBadge(n) {
  const tab = document.getElementById('tabTasks');
  if (tab) tab.textContent = n > 0 ? `待办 (${n})` : '待办';
  const btn = document.getElementById('panelBtn');
  if (btn) btn.title = n > 0 ? `记录（${n} 项待你处理）` : '历史会话、待确认操作与用量';
}
function stepBrief(t) {
  const text = String((t && (t.step_description || t.description || t.step_id)) || '').trim();
  if (!text) return '当前步骤';
  const first = text.split(/[，,、；;。\n]/).map(s => s.trim()).filter(Boolean)[0] || text;
  return first.length > 48 ? `${first.slice(0, 48)}…` : first;
}
function taskParamsText(params) {
  if (!params || typeof params !== 'object') return '';
  return Object.entries(params)
    .filter(([, v]) => v !== '' && v !== null && v !== undefined)
    .map(([k, v]) => `${k}：${typeof v === 'boolean' ? (v ? '是' : '否') : v}`)
    .join('\n');
}
async function taskHistoryText(t) {
  if (!t || !t.session_id) return '';
  try {
    const r = await apiFetch(`/api/sessions/${encodeURIComponent(t.session_id)}/history`,
                          { cache: 'no-store', headers: authHdr() });
    if (!r.ok) return '';
    const d = await r.json();
    const msgs = (d.messages || []).filter(m => m.role === 'assistant');
    if (!msgs.length) return '';
    const summary = [...msgs].reverse().find(m => String(m.content || '').includes('流程实例'));
    const picked = summary || msgs[msgs.length - 1];
    let text = String(picked.content || '').trim();
    const start = text.indexOf('本次提交的参数');
    if (start >= 0) {
      const rest = text.slice(start);
      const end = rest.indexOf('\n**', 5);
      text = (end > 0 ? rest.slice(0, end) : rest).trim();
    }
    return text.slice(0, 3000);
  } catch (e) {
    return '';
  }
}
async function addTaskCard(t) {
  const card = document.createElement('details');
  card.className = 'task-card';
  card.dataset.taskId = t.task_id || '';
  card.open = true;
  const summary = document.createElement('summary');
  summary.textContent = `待办：${t.workflow_name || '流程'} · ${stepBrief(t)}（任务 ${t.task_id}）`;
  card.appendChild(summary);
  let request = (String(t.request || '').trim() || taskParamsText(t.params)).trim();
  if (!request) request = await taskHistoryText(t);
  if (request) {
    const label = document.createElement('div');
    label.className = 'task-card-label';
    label.textContent = '申请内容';
    const body = document.createElement('div');
    body.className = 'task-card-text';
    renderFileLinks(body, request);
    card.append(label, body);
  }
  const files = Array.isArray(t.attachments) ? t.attachments : [];
  if (files.length) {
    const label = document.createElement('div');
    label.className = 'task-card-label';
    label.textContent = '申请材料';
    card.appendChild(label);
    for (const f of files) {
      const name = String((f && f.name) || '附件');
      const url = String((f && f.url) || '');
      const row = document.createElement('div');
      row.className = 'task-card-file';
      if (isDownloadUrl(url)) {
        const a = document.createElement('a');
        a.href = '#';
        a.textContent = `📄 ${name}`;
        a.onclick = (e) => { e.preventDefault(); downloadFile(url); };
        row.appendChild(a);
      } else {
        const span = document.createElement('span');
        span.textContent = `📄 ${name}`;
        row.appendChild(span);
      }
      const chars = Number(f && f.chars) || 0;
      if (chars) {
        const meta = document.createElement('span');
        meta.style.color = 'var(--dim)';
        meta.textContent = f.truncated
          ? `（共 ${chars} 字，以下为前 ${String(f.text || '').length} 字）`
          : `（${chars} 字）`;
        row.appendChild(meta);
      }
      card.appendChild(row);
      const preview = String((f && f.text) || '').trim();
      if (preview) {
        const pre = document.createElement('pre');
        pre.className = 'task-card-file-text';
        pre.textContent = preview;
        card.appendChild(pre);
      }
    }
  }
  for (const p of (t.prior_steps || [])) {
    const result = String((p && p.result) || '').trim();
    if (!result) continue;
    const label = document.createElement('div');
    label.className = 'task-card-label';
    label.textContent = `已完成：${stepBrief(p)}`;
    const body = document.createElement('div');
    body.className = 'task-card-text';
    renderFileLinks(body, result);
    card.append(label, body);
  }
  if (t.instance_id) {
    const actions = document.createElement('div');
    actions.className = 'task-card-actions';
    const flowBtn = document.createElement('button');
    flowBtn.type = 'button';
    flowBtn.className = 'task-card-link';
    flowBtn.textContent = '查看流程图';
    flowBtn.onclick = () => showFlowInChat(t.instance_id);
    actions.appendChild(flowBtn);
    card.appendChild(actions);
  }
  const hint = document.createElement('div');
  hint.className = 'task-card-hint';
  hint.textContent = '直接回复「同意」「驳回」或「已完成」即可';
  card.appendChild(hint);
  chat.appendChild(card);
  chat.scrollTop = chat.scrollHeight;
}

function showTaskInChat(t) {
  if (!t) return;
  panel.classList.remove('open');
  const existing = [...chat.querySelectorAll('.task-card')]
    .find(el => el.dataset.taskId === t.task_id);
  if (existing) {
    existing.open = true;
    existing.scrollIntoView({ block: 'nearest' });
  } else {
    addTaskCard(t);
  }
  input.focus();
}

const FLOW_STATUS_TEXT = {
  pending: '未开始', running: '处理中', waiting: '等待处理',
  approved: '已同意', completed: '已完成', rejected: '已驳回',
  failed: '失败', aborted: '已中止'
};
function flowStatusText(status) {
  return FLOW_STATUS_TEXT[status] || status || '未知';
}
function flowDecisionText(decision) {
  return ({ approve: '同意', reject: '驳回', submit: '提交完成' })[decision] || '';
}
async function addFlowCard(flow) {
  const card = document.createElement('details');
  card.className = 'flow-card';
  card.dataset.instanceId = flow.instance_id || '';
  card.open = true;
  const summary = document.createElement('summary');
  summary.textContent = `流程：${flow.definition_name || '流程'} · ${flowStatusText(flow.status)}`;
  card.appendChild(summary);
  const meta = document.createElement('div');
  meta.className = 'flow-instance-meta';
  const bits = [
    `实例 ${flow.instance_id || '未知'}`,
    `发起人 ${flow.initiator || '未知'}${flow.department ? `（${flow.department}）` : ''}`,
    flow.started_at ? `开始 ${fmtTime(flow.started_at)}` : ''
  ].filter(Boolean);
  if (flow.current_step && flow.current_step.step_id) {
    bits.push(`当前：${stepBrief(flow.current_step)}`);
  }
  meta.textContent = bits.join(' · ');
  card.appendChild(meta);
  if (flow.error) {
    const err = document.createElement('div');
    err.className = 'flow-step-detail';
    err.textContent = String(flow.error);
    card.appendChild(err);
  }
  const list = document.createElement('ol');
  list.className = 'flow-steps';
  for (const step of (flow.steps || [])) {
    const status = step.status || 'pending';
    const item = document.createElement('li');
    item.className = `flow-step is-${status}`;
    const dot = document.createElement('span');
    dot.className = 'flow-step-dot';
    const title = document.createElement('div');
    title.className = 'flow-step-title';
    const name = document.createElement('span');
    name.textContent = `${step.step_index || ''}. ${step.description || step.step_id || '步骤'}`;
    const pill = document.createElement('span');
    pill.className = `flow-status flow-status-${status}`;
    pill.textContent = flowStatusText(status);
    title.append(name, pill);
    const info = document.createElement('div');
    info.className = 'flow-step-meta';
    const rows = [`角色：${step.role_name || step.role_id || '未指定'}`];
    if (step.actor) rows.push(`处理人：${step.actor}`);
    if (step.assignees && step.assignees.length) {
      rows.push(`${status === 'waiting' ? '等待' : '候选人'}：${step.assignees.join('、')}`);
    }
    if (step.decision) rows.push(`决定：${flowDecisionText(step.decision) || step.decision}`);
    if (step.updated_at) rows.push(`更新：${fmtTime(step.updated_at)}`);
    info.textContent = rows.join(' · ');
    item.append(dot, title, info);
    const detail = String(step.detail || '').trim();
    if (detail) {
      const pre = document.createElement('div');
      pre.className = 'flow-step-detail';
      pre.textContent = detail;
      item.appendChild(pre);
    }
    list.appendChild(item);
  }
  card.appendChild(list);
  chat.appendChild(card);
  chat.scrollTop = chat.scrollHeight;
}
async function showFlowInChat(instanceId) {
  if (!instanceId) return;
  panel.classList.remove('open');
  const existing = [...chat.querySelectorAll('.flow-card')]
    .find(el => el.dataset.instanceId === instanceId);
  if (existing) {
    existing.open = true;
    existing.scrollIntoView({ block: 'nearest' });
    input.focus();
    return;
  }
  try {
    const r = await apiFetch(`/api/workflow-tasks/instances/${encodeURIComponent(instanceId)}`,
                          { cache: 'no-store', headers: authHdr() });
    const d = await r.json();
    if (!r.ok) {
      addDivider(d.detail || d.error || '流程图加载失败');
      return;
    }
    await addFlowCard(d);
  } catch (e) {
    addDivider('流程图加载失败: ' + e.message);
  }
  input.focus();
}
async function refreshPendingTasks() {
  try {
    const r = await apiFetch('/api/workflow-tasks/pending', { cache: 'no-store', headers: authHdr() });
    if (!r.ok) return;
    const d = await r.json();
    const list = d.tasks || [];
    setPendingBadge(list.length);
    window.__knownTaskIds = window.__knownTaskIds || new Set();
    const fresh = list.filter(t => !window.__knownTaskIds.has(t.task_id));
    for (const t of list) window.__knownTaskIds.add(t.task_id);
    for (const t of fresh.slice(0, 5)) {
      await addTaskCard(t);
    }
    if (fresh.length > 5) {
      addDivider(`另有 ${fresh.length - 5} 项待办，点右上角「记录」查看全部`);
    }
  } catch (e) { /* 待办提醒失败不影响正常使用 */ }
}
refreshPendingTasks();
setInterval(refreshPendingTasks, 15000);

const panel = document.getElementById('panel');
const panelBody = document.getElementById('panelBody');
let panelTab = 'sessions';

function bindKeyboardButton(element, action) {
  element.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      action();
    }
  });
}
document.getElementById('panelBtn').onclick = () => {
  setPanelOpen(panel, !panel.classList.contains('open'), renderPanel);
};
document.getElementById('panelClose').onclick = () => setPanelOpen(panel, false, renderPanel);
document.getElementById('tabSessions').onclick = () => { panelTab = 'sessions'; renderPanel(); };
document.getElementById('tabTasks').onclick = () => { panelTab = 'tasks'; renderPanel(); };
document.getElementById('tabFlows').onclick = () => { panelTab = 'flows'; renderPanel(); };
document.getElementById('tabApprovals').onclick = () => { panelTab = 'approvals'; renderPanel(); };
document.getElementById('tabUsage').onclick = () => { panelTab = 'usage'; renderPanel(); };
for (const id of ['panelBtn', 'panelClose', 'tabSessions', 'tabTasks', 'tabFlows', 'tabApprovals', 'tabUsage', 'consoleBtn', 'userBadge']) {
  const element = document.getElementById(id);
  bindKeyboardButton(element, () => element.click());
}
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && panel.classList.contains('open')) {
    setPanelOpen(panel, false, renderPanel);
    document.getElementById('panelBtn').focus();
  }
});

function switchSession(id) {
  sessionId = id;
  if (id) localStorage.setItem('poc_session', id);
  else localStorage.removeItem('poc_session');
  chat.innerHTML = '';
  panel.classList.remove('open');
  if (id) loadHistory().then(() => loadSessionNotifications());
  else renderWelcome();
  input.focus();
}

function panelHint(text) {
  const div = document.createElement('div');
  div.className = 'divider';
  div.textContent = text;
  panelBody.appendChild(div);
}


async function renderPanel() {
  const tabMap = { tabSessions: 'sessions', tabTasks: 'tasks', tabFlows: 'flows', tabApprovals: 'approvals', tabUsage: 'usage' };
  for (const [id, name] of Object.entries(tabMap))
    document.getElementById(id).classList.toggle('active', panelTab === name);
  panelBody.innerHTML = '';
  for (const [id, name] of Object.entries(tabMap))
    document.getElementById(id).setAttribute('aria-pressed', String(panelTab === name));
  if (panelTab === 'sessions') {
    const btn = document.createElement('button');
    btn.id = 'newSessBtn';
    btn.textContent = '＋ 新会话';
    btn.onclick = () => switchSession(null);
    panelBody.appendChild(btn);
    if (authMode) {
      const form = document.createElement('div');
      form.className = 'claim-form';
      const input = document.createElement('input');
      input.type = 'text';
      input.placeholder = '粘贴会话链接或会话 ID';
      input.setAttribute('aria-label', '认领会话');
      const claim = document.createElement('button');
      claim.textContent = '认领';
      const submit = () => {
        const id = normalizeSessionId(input.value);
        if (!id) { input.focus(); return; }
        claim.disabled = true;
        claimSession(id).finally(() => { claim.disabled = false; });
      };
      claim.onclick = submit;
      input.onkeydown = event => {
        if (event.key === 'Enter') { event.preventDefault(); submit(); }
      };
      form.append(input, claim);
      panelBody.appendChild(form);
    }
    try {
      const r = await apiFetch('/api/sessions', { cache: 'no-store', headers: authHdr() });
      const d = await r.json();
      const list = d.sessions || [];
      if (!list.length) panelEmpty(panelBody, '暂无历史会话');
      for (const s of list) {
        const item = document.createElement('div');
        item.className = 'sess-item' + (s.session_id === sessionId ? ' current' : '');
        const title = document.createElement('div');
        title.textContent = (s.first_message || '（空会话）').slice(0, 30);
        const meta = document.createElement('div');
        meta.className = 'meta';
        meta.textContent = `${s.session_id} · ${s.messages} 条 · ${s.user_id} · ${fmtTime(s.last_active)}`;
        item.append(title, meta);
        item.onclick = () => switchSession(s.session_id);
        panelBody.appendChild(item);
      }
    } catch (e) {
      panelHint('会话列表加载失败: ' + e.message);
    }
  } else if (panelTab === 'tasks') {
    try {
      const r = await apiFetch('/api/workflow-tasks/pending', { cache: 'no-store', headers: authHdr() });
      const d = await r.json();
      const list = d.tasks || [];
      if (!list.length) panelEmpty(panelBody, '没有待你处理的任务');
      for (const t of list) {
        const item = document.createElement('div');
        item.className = 'sess-item' + (t.session_id === sessionId ? ' current' : '');
        const title = document.createElement('div');
        title.textContent = `${t.workflow_name || '流程'} · ${stepBrief(t)}`;
        title.title = t.step_description || t.step_id || '';
        const meta = document.createElement('div');
        meta.className = 'meta';
        meta.textContent = `${t.task_id} · ${t.role_id} · ${fmtTime(t.created_at)}`;
        const hint = document.createElement('div');
        hint.className = 'meta';
        hint.textContent = '点击在对话中查看，直接回复「同意」「驳回」或「已完成」';
        item.append(title, meta, hint);
        item.onclick = () => showTaskInChat(t);
        panelBody.appendChild(item);
      }
      setPendingBadge(list.length);
    } catch (e) {
      panelHint('待办加载失败: ' + e.message);
    }
  } else if (panelTab === 'flows') {
    try {
      const r = await apiFetch('/api/workflow-tasks/instances', { cache: 'no-store', headers: authHdr() });
      const d = await r.json();
      const list = d.instances || [];
      if (!list.length) panelEmpty(panelBody, '暂无你参与或发起的流程');
      for (const f of list) {
        const item = document.createElement('div');
        item.className = 'sess-item';
        const title = document.createElement('div');
        title.textContent = `${f.definition_name || '流程'} · ${flowStatusText(f.status)}`;
        const meta = document.createElement('div');
        meta.className = 'meta';
        meta.textContent = `${f.instance_id} · 发起人 ${f.initiator || '未知'} · ${fmtTime(f.started_at)}`;
        const current = document.createElement('div');
        current.className = 'meta';
        current.textContent = f.current_step && f.current_step.step_id
          ? `当前：${stepBrief(f.current_step)}` : '流程已结束';
        item.append(title, meta, current);
        item.onclick = () => showFlowInChat(f.instance_id);
        panelBody.appendChild(item);
      }
    } catch (e) {
      panelHint('流程列表加载失败: ' + e.message);
    }
  } else if (panelTab === 'approvals') {
    const emoji = { pending: '⏳ 待审批', approved: '✅ 已批准', rejected: '❌ 已拒绝', expired: '⏱ 已过期', abandoned: '⚠️ 已弃置' };
    // v0.35.0 执行态（与业务状态正交）：approved 之后由后台 worker 认领执行
    const resumeText = { resuming: '后台执行中', done: '执行完成', failed: '执行失败' };
    try {
      const r = await apiFetch('/api/approvals', { cache: 'no-store', headers: authHdr() });
      const d = await r.json();
      const list = d.approvals || [];
      if (!list.length) panelEmpty(panelBody, '暂无审批记录');
      for (const a of list) {
        const item = document.createElement('div');
        item.className = 'appr-item' + (a.status === 'pending' ? ' pending' : '');
        const title = document.createElement('div');
        title.textContent = `${emoji[a.status] || a.status} · ${a.tool}`;
        const meta = document.createElement('div');
        meta.className = 'meta';
        const who = (a.user_id ? ` · 创建人 ${a.user_id}` : '')
          + (a.decided_by ? ` · 决议人 ${a.decided_by}` : '')
          + (a.worker_id ? ` · 发起进程 ${a.worker_id}` : '')
          + (resumeText[a.resume_state] ? ` · ${resumeText[a.resume_state]}` : '')
          + (a.executed_at ? ` · 已执行 ${fmtTime(a.executed_at)}` : '');
        meta.textContent = `${fmtTime(a.created)}${who} · ${(a.args || '').slice(0, 80)}`;
        item.append(title, meta);
        if (a.status === 'pending') {
          // 待决议入口：刷新/换会话后仍可在此批准或拒绝。
          // v0.35.0 起审批与执行解耦：批准后由后台 worker 恢复中断现场，
          // 原对话是否还开着都不影响执行结果（结果写回该会话历史）。
          const btns = document.createElement('div');
          btns.className = 'btns';
          const okBtn = document.createElement('button');
          okBtn.className = 'approve-btn';
          okBtn.textContent = '批准';
          const noBtn = document.createElement('button');
          noBtn.className = 'reject-btn';
          noBtn.textContent = '拒绝';
          const st = document.createElement('span');
          st.className = 'approval-status';
          const submit = async (approve) => {
            okBtn.disabled = noBtn.disabled = true;
            st.textContent = '提交中…';
            try {
              const r = await apiFetch('/api/approve', {
                method: 'POST',
                headers: authHdr({ 'Content-Type': 'application/json' }),
                body: JSON.stringify({ approval_id: a.aid, approve })
              });
              const d = await r.json();
              st.textContent = d.ok ? (approve ? '已批准 ✓' : '已拒绝 ✗')
                : (d.error === 'forbidden' ? '无权限决议' : '审批已失效');
              setTimeout(renderPanel, 600);
            } catch (e) {
              st.textContent = '提交失败: ' + e.message;
              okBtn.disabled = noBtn.disabled = false;
            }
          };
          okBtn.onclick = () => submit(true);
          noBtn.onclick = () => submit(false);
          btns.append(okBtn, noBtn, st);
          const note = document.createElement('div');
          note.className = 'note';
          note.textContent = '批准后由后台继续执行，无需保持原对话打开；执行结果会写回该会话';
          item.append(btns, note);
        }
        panelBody.appendChild(item);
      }
    } catch (e) {
      panelHint('审批记录加载失败: ' + e.message);
    }
  } else {  // usage：Token 消耗聚合（/api/usage，user 角色服务端强制只看本人）
    const fmtN = n => (n || 0).toLocaleString();
    const row = (title, meta) => {
      const item = document.createElement('div');
      item.className = 'sess-item';
      const t = document.createElement('div');
      t.textContent = title;
      const m = document.createElement('div');
      m.className = 'meta';
      m.textContent = meta;
      item.append(t, m);
      panelBody.appendChild(item);
    };
    try {
      const r = await apiFetch('/api/usage', { cache: 'no-store', headers: authHdr() });
      const d = await r.json();
      const t = d.total || {};
      panelHint(`合计 ${t.calls || 0} 次模型调用 · 输入 ${fmtN(t.prompt_tokens)} + 输出 ${fmtN(t.completion_tokens)} = ${fmtN(t.total_tokens)} tokens`);
      if (!(d.by_user || []).length && !(d.by_session || []).length) panelEmpty(panelBody, '暂无用量记录（聊一轮即产生计量）');
      if ((d.by_user || []).length) {
        panelHint('按用户');
        for (const u of d.by_user) row(u.user_id || '(anonymous)', `${u.calls} 次调用 · ${fmtN(u.total_tokens)} tokens`);
      }
      if ((d.by_session || []).length) {
        panelHint('按会话');
        for (const s of d.by_session) row(s.session_id, `${s.user_id || 'anonymous'} · ${s.calls} 次调用 · ${fmtN(s.total_tokens)} tokens`);
      }
      // 6.8：run 级视图以 run_records 为准（含零模型调用的取消/失败 run），
      // 合并 by_run 的 token 与模型耗时；差集（历史未观测、触发式 run 等）也
      // 列出并标注「等待时长未观测」——不用 0 冒充，取消/失败不混进完成
      const usageRuns = new Map((d.by_run || []).map(x => [x.run_id, x]));
      const runs = (d.wall_runs || []).map(w => Object.assign({}, usageRuns.get(w.run_id) || {}, w));
      for (const x of usageRuns.values()) {
        if (!runs.some(r => r.run_id === x.run_id)) runs.push(x);
      }
      if (runs.length) {
        panelHint('按运行（最近 50 次，含取消）');
        const dayOf = sec => {
          const dt = new Date(sec * 1000);
          return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
        };
        for (const x of runs) {
          const st = x.status === 'cancelled' ? '已取消'
            : x.status === 'timeout' ? '超时'
            : x.status === 'error' ? '失败'
            : x.status === 'ok' ? '完成'
            : (x.failed_calls ? '有失败调用' : '状态未记录');
          const wall = (x.wall_ms === null || x.wall_ms === undefined)
            ? '等待时长未观测' : `端到端等待 ${fmtDur(x.wall_ms)}`;
          const model = (x.calls === undefined)
            ? '无模型调用' : `模型耗时 ${fmtDur(x.duration_ms || 0)}`;
          const tokens = (x.calls === undefined) ? '0 tokens'
            : (x.worker_tokens > 0
              ? `主图 ${fmtN(x.total_tokens - x.worker_tokens)} + worker ${fmtN(x.worker_tokens)} tokens`
              : `${fmtN(x.total_tokens)} tokens`);
          row(`${x.date || dayOf(x.started_at)} ${String(x.run_id).slice(0, 8)} · ${st}`,
            `${x.user_id || 'anonymous'} · ${model} · ${wall} · ${tokens}`);
        }
      }
    } catch (e) {
      panelHint('用量加载失败: ' + e.message);
    }
  }
}

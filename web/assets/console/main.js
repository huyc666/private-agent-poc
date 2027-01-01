import { auth, authHdr } from './auth.js';
import { $, esc, toast, fmtTime, api, revealInView } from './api.js';
import { statusOf } from './users.js';
import { packStatusPill, packDraftStatusPill, packDraftDuration, packDraftTokenText, packDraftGapKindLabel } from './packs.js';
import { fmtInt, fmtCost, usageDaysParam } from './usage.js';
import { fmtMs, logParamTime } from './logs.js';
import { initCapacityView, enterCapacityView, leaveCapacityView } from './capacity.js';

// ---- 凭据（v0.17.37 P0-2：pat- 登录态走 HttpOnly Cookie；pak- Key 仅 JS 内存）----
try { localStorage.removeItem('poc_key'); } catch (e) {}   // 清历史版本残留令牌
let me = null;   // {username, role, department}
let lastLoadedUser = null;   // v0.17.29 修复问题4：仅身份（含角色）变化时重建视图，
                             // 避免 health 5s 轮询销毁行内编辑框/弹窗
let lastHealth = null;   // v0.31.0：沙箱页复用 health 的执行模式与自动构建开关
let modalTrigger = null;
function openModal(id) {
  modalTrigger = document.activeElement;
  $(id).classList.add('open');
  $(id).setAttribute('role', 'dialog');
  $(id).setAttribute('aria-modal', 'true');
  const heading = $(id).querySelector('h3[id]');
  if (heading) $(id).setAttribute('aria-labelledby', heading.id);
  $(id).querySelector('button').focus();
}
function closeModal(id) {
  $(id).classList.remove('open');
  if (modalTrigger && modalTrigger.isConnected) modalTrigger.focus();
}
document.querySelectorAll('[data-close]').forEach(b =>
  b.onclick = () => closeModal(b.dataset.close));
document.addEventListener('keydown', event => {
  const mask = document.querySelector('.modal-mask.open');
  if (event.key === 'Escape') {
    if (mask) closeModal(mask.id);
  } else if (event.key === 'Tab' && mask) {
    const controls = [...mask.querySelectorAll('button, input, select, textarea, a[href]')]
      .filter(element => !element.disabled && element.offsetParent !== null);
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }
});

// ---- 健康检查与身份判定（AC1：仅 admin 有控制台）----
async function checkHealth() {
  const status = $('statusBadge');
  try {
    const r = await fetch('/api/health', { cache: 'no-store', headers: authHdr() });
    if (!r.ok) throw new Error(r.status);
    const h = await r.json();
    status.textContent = h.mode === 'mock' ? '演示模式' : '已连接';
    status.className = 'badge online';
    lastHealth = h;
    if (h.auth_enabled && !h.identity) {        // 未登录 → 登录遮罩
      // 登录框已打开时不重复弹（与 index.html 同一教训：否则 5s 轮询
      // 每轮抢一次焦点、清一次错误提示——用户正输密码时焦点被跳回用户名框）
      if (!$('loginMask').classList.contains('open')) showLogin();
      return;
    }
    me = h.identity || { username: 'anonymous', role: 'admin', department: '' };
    $('loginMask').classList.remove('open');
    $('userBadge').textContent = me.username;
    // Q1 按角色渲染：admin 全部页签；approver「审批」+ 通用页签；
    // user「记忆管理」+ 通用页签（v0.32.0：通用页签显式列出，不再靠 admin-only 反推）
    const isAdmin = me.role === 'admin';
    const isUser = me.role === 'user';
    $('denyBox').style.display = 'none';
    $('roleBadge').className = isAdmin ? 'badge role-admin' : (isUser ? 'badge role-user' : 'badge role-approver');
    $('roleBadge').textContent = isAdmin ? '管理员' : (isUser ? '用户' : '审批人');
    $('roleBadge').style.display = '';
    $('mainView').style.display = '';
    applyKbRoleView();   // v0.81：知识库页按角色切换管理视图 / 只读视图
    document.querySelectorAll('.ctab').forEach(t => {
      const roles = (t.dataset.roles || '').split(',').filter(Boolean);
      const allowed = roles.length
        ? roles.includes(me.role)
        : (isAdmin || !t.dataset.adminOnly
           || (isUser && t.dataset.view === 'view-memories'));
      t.style.display = allowed ? '' : 'none';
    });
    document.querySelectorAll('.cgroup').forEach(g => {
      const panel = document.querySelector('.ctabs[data-group="' + g.dataset.group + '"]');
      const anyVisible = panel && Array.from(panel.querySelectorAll('.ctab')).some(t => t.style.display !== 'none');
      g.hidden = !anyVisible;
    });
    const identityKey = me.username + ':' + me.role;   // 身份或角色变化都重建视图
    if (lastLoadedUser !== identityKey) {
      lastLoadedUser = identityKey;
      if (isAdmin) { switchTab('view-users'); loadUsers(); }
      else if (isUser) { switchTab('view-memories'); loadMemories(); }
      else { switchTab('view-approvals'); loadApprovals(); }
    }
    renderSandboxMode();   // 沙箱页状态随 health 轮询刷新（v0.31.0）
  } catch (e) {
    status.textContent = '服务离线，每 5 秒自动重连';
    status.className = 'badge offline';
  }
}

// ---- 登录（账号密码 → pat-；或 pak- Key）----
function showLogin(msg) {
  $('loginErr').textContent = msg || '';
  $('loginMask').classList.add('open');
  setTimeout(() => $('loginUser').focus(), 50);
}
async function doLogin() {
  const u = $('loginUser').value.trim(), p = $('loginPass').value;
  if (!u || !p) { $('loginErr').textContent = '请输入用户名和密码'; return; }
  const btn = $('loginBtn');
  btn.disabled = true; $('loginErr').textContent = '';
  try {
    const r = await fetch('/api/auth/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: u, password: p })
    });
    if (!r.ok) { $('loginErr').textContent = r.status === 401 ? '用户名或密码错误' : '登录失败（' + r.status + '）'; return; }
    const d = await r.json();
    $('loginPass').value = '';
    auth.apiKey = '';   // 登录态在 HttpOnly Cookie（响应 token 不再由前端持有）
    $('loginMask').classList.remove('open');
    checkHealth();
  } catch (e) { $('loginErr').textContent = '网络错误，请稍后再试'; }
  finally { btn.disabled = false; }
}
$('loginBtn').onclick = doLogin;
$('loginPass').onkeydown = e => { if (e.key === 'Enter') doLogin(); };
$('keyBtn').onclick = () => {
  const v = $('loginKey').value.trim();
  if (!v) { $('loginErr').textContent = '请输入 API Key'; return; }
  auth.apiKey = v;   // pak- Key 仅存 JS 内存（不落任何存储，刷新即失）
  $('loginMask').classList.remove('open');
  checkHealth();
};
$('backBtn').onclick = () => { location.href = '/'; };

// ---- 用户列表（AC2）----
async function loadUsers() {
  const { ok, status, data } = await api('/api/admin/users');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { $('mainView').style.display = 'none'; $('denyBox').style.display = 'block'; return; }
  if (!ok) { toast('加载用户列表失败'); return; }
  renderRows(data.users || []);
}
// ---- 页签切换（懒加载与 view-audit 同构：首次进入才拉数据）----
const groupLastView = {};   // 每个分类记住上次停留的二级页签
function switchTab(view) {
  document.querySelectorAll('.ctab').forEach(x => {
    x.classList.toggle('active', x.dataset.view === view);
    x.setAttribute('aria-pressed', String(x.dataset.view === view));
  });
  const activeTab = document.querySelector('.ctab.active');
  const panel = activeTab ? activeTab.closest('.ctabs') : null;
  const group = panel ? panel.dataset.group : '';
  if (group) groupLastView[group] = view;
  document.querySelectorAll('.cnav .ctabs').forEach(p => { p.hidden = p.dataset.group !== group; });
  document.querySelectorAll('.cgroup').forEach(g => {
    const on = g.dataset.group === group;
    g.classList.toggle('active', on);
    g.setAttribute('aria-selected', String(on));
  });
  const groupBar = document.querySelector('.cgroups');
  const activeGroup = groupBar ? groupBar.querySelector('.cgroup.active') : null;
  if (activeGroup) {
    const barRect = groupBar.getBoundingClientRect();
    const groupRect = activeGroup.getBoundingClientRect();
    if (groupRect.left < barRect.left || groupRect.right > barRect.right) {
      groupBar.scrollLeft += groupRect.left - barRect.left - 12;
    }
  }
  if (activeTab && activeTab.scrollIntoView) {
    activeTab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  document.querySelectorAll('.view').forEach(v =>
    v.classList.toggle('active', v.id === view));
  if (view === 'view-audit' && !$('auditRows').children.length) loadAudit();
  if (view === 'view-sessions' && !$('sessionRows').children.length) loadSessions();
  if (view === 'view-packs' && !$('packRows').children.length) loadPacks();
  if (view === 'view-kb' && !(kbIsAdmin() ? $('kbRows') : $('kbMineRows')).children.length) loadKb();
  if (view === 'view-uploads' && !$('uploadRows').children.length) loadUploads();
  if (view === 'view-outputs' && !$('outputRows').children.length) loadOutputs();
  if (view === 'view-usage' && !$('usageUserRows').children.length) loadUsage();
  if (view === 'view-market' && !$('marketRows').children.length) loadMarket();
  if (view === 'view-instances' && !$('instanceRows').children.length) loadInstances();
  if (view === 'view-drafts' && !$('draftRows').children.length) loadDrafts();
  if (view === 'view-pack-drafts') {
    initPackUpdateForm();
    if (!$('packDraftRows').children.length) loadPackDrafts();
  }
  if (view === 'view-connectors' && !$('connectorRows').children.length) loadConnectors();
  if (view === 'view-sandbox') renderSandboxMode();
  if (view === 'view-logs' && !$('logRows').children.length) loadLogs();
  if (view === 'view-schedules' && !$('scheduleRows').children.length) loadSchedules();
  if (view === 'view-preflight' && !$('preflightRows').children.length) showPreflightIdle();
  if (view === 'view-capacity') enterCapacityView();
  if (view !== 'view-capacity') leaveCapacityView();
  if (view === 'view-approvals' && !$('approvalRows').children.length) loadApprovals();
  if (view === 'view-memories' && !$('memoryRows').children.length) loadMemories();
}
document.querySelectorAll('.ctab').forEach(t => t.onclick = () => switchTab(t.dataset.view));
document.querySelectorAll('.cgroup').forEach(g => g.onclick = () => {
  const panel = document.querySelector('.ctabs[data-group="' + g.dataset.group + '"]');
  if (!panel) return;
  const tabs = Array.from(panel.querySelectorAll('.ctab'));
  const remembered = tabs.find(t => t.dataset.view === groupLastView[g.dataset.group] && t.style.display !== 'none');
  const target = remembered || tabs.find(t => t.style.display !== 'none');
  if (target) switchTab(target.dataset.view);
});
document.querySelectorAll('[role="button"]').forEach(element =>
  element.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      element.click();
    }
  }));
const AUDIT_PILL = {
  '登录成功': 'pill st-ok', '审批通过': 'pill st-ok',
  '登录失败': 'pill st-revoked', '吊销账号': 'pill st-revoked', '审批驳回': 'pill st-revoked',
  '创建用户': 'pill role-admin', '轮换 Key': 'pill role-admin', '重置密码': 'pill role-admin',
  '设角色': 'pill role-admin', '设部门': 'pill role-admin',
  '停用包': 'pill role-admin', '启用包': 'pill role-admin',
  '新建知识库': 'pill role-admin', '修改包授权': 'pill role-admin',
  '知识库文档上传': 'pill role-admin', '重建知识库索引': 'pill role-admin',
  '知识库文档删除': 'pill st-revoked', '知识库批量导入': 'pill role-admin',
  '调度执行失败': 'pill st-revoked',
};
async function loadAudit() {
  const params = new URLSearchParams();
  if ($('afActor').value.trim()) params.set('actor', $('afActor').value.trim());
  if ($('afAction').value) params.set('action', $('afAction').value);
  params.set('limit', 500);
  const { ok, status, data } = await api('/api/audit?' + params.toString());
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载审计日志失败'); return; }
  const rows = data.records || [];
  const tb = $('auditRows');
  tb.innerHTML = '';
  for (const r of rows) {
    const tr = document.createElement('tr');
    const pill = AUDIT_PILL[r.action];
    tr.innerHTML =
      `<td>${fmtTime(r.ts / 1000)}</td>` +
      `<td>${esc(r.actor || '（未知）')}</td>` +
      `<td>${esc(r.role || '—')}</td>` +
      `<td>${pill ? `<span class="${pill}">${esc(r.action)}</span>` : esc(r.action)}</td>` +
      `<td class="detail-cell" title="${esc(r.target)}">${esc(r.target || '—')}</td>` +
      `<td class="detail-cell" title="${esc(r.detail)}">${esc(r.detail || '—')}</td>`;
    tb.appendChild(tr);
  }
  // limit=500 单次拉取，超量时该数是截断后的条数而非全库总数（评审 C4）
  $('afCount').textContent = `已加载 ${rows.length} 条（单次上限 500）`;
  $('auditEmpty').style.display = rows.length ? 'none' : 'block';
}
$('afQuery').onclick = loadAudit;
$('afReset').onclick = () => {
  $('afActor').value = ''; $('afAction').value = '';
  loadAudit();
};
$('afExport').onclick = () => {
  const params = new URLSearchParams();
  if ($('afActor').value.trim()) params.set('actor', $('afActor').value.trim());
  if ($('afAction').value) params.set('action', $('afAction').value);
  const url = '/api/audit/export' + (params.toString() ? '?' + params : '');
  // 带 Authorization 的下载：fetch 读 blob 再触发保存（window.open 无法带自定义头）
  fetch(url, { headers: authHdr() }).then(r => {
    if (!r.ok) throw new Error(r.status);
    return r.blob();
  }).then(b => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(b);
    a.download = 'audit_log.csv';
    a.click();
    URL.revokeObjectURL(a.href);
  }).catch(() => toast('导出失败（无权限或登录已过期）'));
};
function renderRows(users) {
  const tb = $('userRows');
  tb.innerHTML = '';
  for (const u of users) {
    const self = u.username === me.username;
    const [stCls, stText] = statusOf(u);
    const tr = document.createElement('tr');
    let ops = '';
    if (u.revoked) {
      ops = '<span class="muted" style="font-size:12px">已吊销不可恢复</span>';
    } else {
      ops =
        `<button class="btn ghost sm" data-act="rotate" data-u="${esc(u.username)}">轮换 Key</button>` +
        `<button class="btn ghost sm" data-act="passwd" data-u="${esc(u.username)}">重置密码</button>`;
      if (self) {
        ops += '<span class="muted" style="font-size:12px;align-self:center">不能操作自己（角色/吊销）</span>';
      } else {
        ops += `<button class="btn ghost sm danger-text" data-act="revoke" data-u="${esc(u.username)}">吊销</button>`;
      }
    }
    const roleCell = self || u.revoked
      ? `<span class="pill ${u.role === 'admin' ? 'role-admin' : ''}">${esc(u.role)}</span>`
      : `<select class="inline" data-act="role" data-u="${esc(u.username)}">
           ${['user', 'approver', 'admin'].map(r =>
             `<option value="${r}"${r === u.role ? ' selected' : ''}>${r}</option>`).join('')}
         </select>`;
    const deptCell = u.revoked || self
      ? (esc(u.department) || '<span class="muted">—</span>')
      : `<span class="cell-edit" data-u="${esc(u.username)}" data-dept="${esc(u.department)}">
           <span class="dept-text">${esc(u.department) || '<span class="muted">— 点击设置</span>'}</span>
         </span>`;
    tr.innerHTML =
      `<td><span class="uname">${esc(u.username)}</span>${self ? '<span class="self-tag">（当前登录）</span>' : ''}</td>` +
      `<td>${roleCell}</td><td>${deptCell}</td>` +
      `<td><span class="pill ${stCls}">${stText}</span></td>` +
      `<td>${u.has_password ? '<span class="pill">已设置</span>' : '<span class="muted">未设置</span>'}</td>` +
      `<td class="nowrap">${u.expires_at ? fmtTime(u.expires_at) : '永不过期'}</td>` +
      `<td class="nowrap">${fmtTime(u.created)}</td>` +
      `<td><div class="ops">${ops}</div></td>`;
    tb.appendChild(tr);
    if (!u.revoked && !self) bindDeptEdit(tr.querySelector('.cell-edit'));
  }
}

// ---- 行内编辑：部门（AC7）----
function bindDeptEdit(cell) {
  if (!cell) return;
  cell.style.cursor = 'pointer';
  cell.title = '点击编辑部门';
  cell.onclick = () => {
    if (cell.querySelector('input')) return;
    const cur = cell.dataset.dept || '';
    const u = cell.dataset.u;
    cell.innerHTML =
      `<input value="${esc(cur)}" maxlength="64">` +
      `<button class="ok" title="保存">✓</button><button class="cancel" title="取消">✕</button>`;
    const input = cell.querySelector('input');
    input.focus(); input.select();
    const save = async () => {
      const { ok, data } = await api(`/api/admin/users/${encodeURIComponent(u)}/department`,
        { method: 'POST', body: JSON.stringify({ department: input.value }) });
      if (!ok) { toast(data.error || '设置失败'); renderRowRestore(cell, cur); return; }
      toast('部门已更新');
      loadUsers();
    };
    const cancel = () => renderRowRestore(cell, cur);
    cell.querySelector('.ok').onclick = e => { e.stopPropagation(); save(); };
    cell.querySelector('.cancel').onclick = e => { e.stopPropagation(); cancel(); };
    input.onkeydown = e => {
      if (e.key === 'Enter') save();
      if (e.key === 'Escape') cancel();
    };
  };
}
function renderRowRestore(cell, cur) {
  cell.innerHTML = `<span class="dept-text">${esc(cur) || '<span class="muted">— 点击设置</span>'}</span>`;
}

// ---- 行内编辑：角色（AC6）----
$('userRows').addEventListener('change', async e => {
  const sel = e.target.closest('select[data-act="role"]');
  if (!sel) return;
  const u = sel.dataset.u, role = sel.value;
  const { ok, data } = await api(`/api/admin/users/${encodeURIComponent(u)}/role`,
    { method: 'POST', body: JSON.stringify({ role }) });
  if (!ok) { toast(data.error || '设置失败'); }
  else { toast(`角色已更新为 ${role}`); _auditLocal('设角色', `${u} → ${role}`); }
  loadUsers();
});

// 客户端操作留痕（AC10 服务端日志的页面对照；审计表随 6.3 落库）
function _auditLocal(action, detail) { console.info(`[admin-ui] ${action} ${detail}`); }

// ---- 操作分发 ----
$('userRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-act]');
  if (!btn) return;
  const u = btn.dataset.u;
  if (btn.dataset.act === 'rotate') { $('rotateUser').textContent = `将轮换用户「${u}」的 API Key。`; $('rotateErr').textContent = ''; $('rotateOk').dataset.u = u; openModal('rotateMask'); }
  if (btn.dataset.act === 'passwd') { $('passTitle').firstChild.textContent = `重置密码「${u}」 `; $('fPassword').value = ''; $('passErr').textContent = ''; $('passOk').dataset.u = u; openModal('passMask'); }
  if (btn.dataset.act === 'revoke') { $('revokeTitle').firstChild.textContent = `吊销账号「${u}」 `; $('revokeUser').textContent = `将吊销用户「${u}」。`; $('revokeErr').textContent = ''; $('revokeOk').dataset.u = u; openModal('revokeMask'); }
});

// ---- 新建用户（AC3）----
$('createBtn').onclick = () => {
  $('fUsername').value = ''; $('fDept').value = ''; $('fDays').value = '0';
  $('fRole').value = 'user'; $('createErr').textContent = '';
  openModal('createMask');
  setTimeout(() => $('fUsername').focus(), 50);
};
$('createOk').onclick = async () => {
  const body = {
    username: $('fUsername').value.trim(),
    role: $('fRole').value,
    department: $('fDept').value.trim(),
    days: Math.max(0, parseInt($('fDays').value || '0', 10))
  };
  const { ok, status, data } = await api('/api/admin/users',
    { method: 'POST', body: JSON.stringify(body) });
  if (!ok) { $('createErr').textContent = (status === 403) ? '需要管理员角色' : (data.error || '创建失败'); return; }
  closeModal('createMask');
  showKeyModal(`用户「${body.username}」已创建`, data.key);
  _auditLocal('创建用户', body.username);
};

// ---- 轮换 Key（AC4）----
$('rotateOk').onclick = async () => {
  const u = $('rotateOk').dataset.u;
  const days = Math.max(0, parseInt($('fRotateDays').value || '0', 10));
  const { ok, status, data } = await api(`/api/admin/users/${encodeURIComponent(u)}/rotate`,
    { method: 'POST', body: JSON.stringify({ days }) });
  if (!ok) { $('rotateErr').textContent = (status === 403) ? '需要管理员角色' : (data.error || '轮换失败'); return; }
  closeModal('rotateMask');
  showKeyModal(`用户「${u}」的 Key 已轮换`, data.key);
  _auditLocal('轮换 Key', u);
};

// ---- 重置密码（AC5）----
$('genPass').onclick = () => {
  const chars = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789';
  const arr = new Uint32Array(12);
  crypto.getRandomValues(arr);
  $('fPassword').value = Array.from(arr, n => chars[n % chars.length]).join('');
};
$('passOk').onclick = async () => {
  const u = $('passOk').dataset.u;
  const password = $('fPassword').value;
  const { ok, status, data } = await api(`/api/admin/users/${encodeURIComponent(u)}/password`,
    { method: 'POST', body: JSON.stringify({ password }) });
  if (!ok) { $('passErr').textContent = (status === 403) ? '需要管理员角色' : (data.error || '设置失败'); return; }
  $('passErr').textContent = '';
  toast(`「${u}」的密码已重置`);
  closeModal('passMask');
  _auditLocal('重置密码', u);
};

// ---- 吊销（AC8）----
$('revokeOk').onclick = async () => {
  const u = $('revokeOk').dataset.u;
  const { ok, status, data } = await api(`/api/admin/users/${encodeURIComponent(u)}/revoke`,
    { method: 'POST' });
  if (!ok) { $('revokeErr').textContent = (status === 403) ? '需要管理员角色' : (data.error || '吊销失败'); return; }
  closeModal('revokeMask');
  toast(`「${u}」已吊销，其 Key 与登录令牌立即失效`);
  _auditLocal('吊销账号', u);
  loadUsers();
};

// ---- 一次性 Key 展示（AC3/AC4 共用）----
function showKeyModal(title, key) {
  $('keyTitle').firstChild.textContent = title + ' ';
  $('keyValue').textContent = key;
  openModal('keyMask');
  loadUsers();   // 列表即时反映新用户/新过期时间
}
$('copyKey').onclick = async () => {
  const v = $('keyValue').textContent;
  try { await navigator.clipboard.writeText(v); toast('已复制到剪贴板'); }
  catch (e) {
    const ta = document.createElement('textarea');
    ta.value = v; document.body.appendChild(ta); ta.select();
    document.execCommand('copy'); ta.remove(); toast('已复制到剪贴板');
  }
};
$('keyDone').onclick = () => closeModal('keyMask');

// ---- 包管理面板（PLAN 3.2）：列表 + 启停（admin 专属，AC1-AC4）----
async function loadPacks() {
  const { ok, status, data } = await api('/api/admin/packs');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('需要管理员角色'); return; }
  if (!ok) { toast('加载包列表失败'); return; }
  renderPacks(data.packs || []);
}
function renderPacks(packs) {
  const tb = $('packRows');
  tb.innerHTML = '';
  for (const p of packs) {
    const [stCls, stText] = packStatusPill(p);
    // 操作列（AC3 + v0.36.0）：平台包只读；领域包按启用位给启停，并始终提供签名/删除
    let ops;
    if (p.platform) {
      ops = '<span class="muted" style="font-size:12px">平台包不可停用或删除</span>';
    } else {
      const name = esc(p.name);
      let toggle;
      if (p.enabled) {
        toggle = `<button class="btn ghost sm danger-text" data-toggle="disable" data-pack="${name}">停用</button>`;
      } else if (p.status !== 'ok') {
        toggle = '<span class="muted" style="font-size:12px">状态异常，修复后方可启用</span>';
      } else {
        toggle = `<button class="btn sm" data-toggle="enable" data-pack="${name}">启用</button>`;
      }
      ops = toggle +
        `<button class="btn ghost sm" data-packsign="${name}">签名</button>` +
        `<button class="btn ghost sm danger-text" data-packdelete="${name}">删除</button>`;
    }
    const roles = (p.allowed_roles || []).join('、') || '全部角色';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(p.name)}</span></td>` +
      `<td>${esc(p.version || '—')}</td>` +
      `<td class="detail-cell" title="${esc(p.description)}">${esc(p.description || '—')}</td>` +
      `<td>${p.status === 'ok'
        ? `<span class="pill st-ok">正常</span>`
        : `<span class="pill ${stCls}" title="${esc(p.error || '')}">${stText}</span>`}</td>` +
      `<td>${p.enabled ? '<span class="pill st-ok">已启用</span>' : '<span class="pill st-revoked">已停用</span>'}</td>` +
      `<td>${p.platform ? '<span class="pill role-admin">平台</span>' : '<span class="muted">领域</span>'}</td>` +
      `<td class="detail-cell">${esc((p.tools || []).join('、') || '—')} · ${esc((p.skills || []).join('、') || '—')}</td>` +
      `<td>${esc(p.trust || 'unsigned')}</td>` +
      `<td class="detail-cell" title="${esc(roles)}">${esc(roles)}</td>` +
      `<td><div class="ops">${ops}</div></td>`;
    tb.appendChild(tr);
  }
  $('packCount').textContent = `共 ${packs.length} 个包`;
}
$('packRefresh').onclick = loadPacks;
$('packRows').addEventListener('click', async e => {
  const toggleBtn = e.target.closest('button[data-toggle]');
  const signBtn = e.target.closest('button[data-packsign]');
  const delBtn = e.target.closest('button[data-packdelete]');
  if (toggleBtn) {
    const name = toggleBtn.dataset.pack;
    const { ok, status, data } = await api(
      `/api/admin/packs/${encodeURIComponent(name)}/${toggleBtn.dataset.toggle}`,
      { method: 'POST' });
    if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (!ok) { toast(data.error || '操作失败'); return; }
    toast(toggleBtn.dataset.toggle === 'disable' ? `「${name}」已停用` : `「${name}」已启用`);
    loadPacks();   // 列表即时反映（AC2）
    return;
  }
  if (signBtn) {
    const name = signBtn.dataset.packsign;
    signBtn.disabled = true;
    const { ok, status, data } = await api(
      `/api/admin/packs/${encodeURIComponent(name)}/sign`, { method: 'POST' });
    signBtn.disabled = false;
    if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (!ok) { toast(data.message || '签名失败'); return; }
    toast(`「${name}」签名结果已返回，详见提示`);
    alert(data.message || '');
    loadPacks();
    return;
  }
  if (delBtn) {
    const name = delBtn.dataset.packdelete;
    if (!confirm(`删除领域包「${name}」会移除整个包目录（工具/技能/提示词/配置），无法恢复。确认删除？`)) return;
    const { ok, status, data } = await api(
      `/api/admin/packs/${encodeURIComponent(name)}/delete`, { method: 'POST' });
    if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (!ok) { toast(data.message || data.error || '删除失败'); return; }
    toast(`「${name}」已删除`);
    loadPacks();
  }
});

/* ================= 知识库管理（v0.79，PLAN P14）================= */
let kbList = [];
let kbSelected = '';
let kbScopePack = '';
function kbIsAdmin() {
  return !me || me.role === 'admin';
}
function applyKbRoleView() {
  const admin = kbIsAdmin();
  document.querySelectorAll('[data-kb-admin="1"]').forEach(el => {
    el.style.display = admin ? '' : 'none';
  });
  $('kbMineCard').style.display = admin ? 'none' : '';
  $('kbRoleHint').style.display = admin ? 'none' : '';
  $('kbRoleHint').textContent = admin
    ? ''
    : '本页对你是只读视图：只显示当前身份可检索的知识库；建库、上传、重建与授权由管理员操作。';
}
async function loadKbMine() {
  const { ok, status, data } = await api('/api/kb/mine');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载知识库清单失败'); return; }
  const libs = data.libraries || [];
  const tb = $('kbMineRows');
  tb.innerHTML = '';
  for (const lib of libs) {
    const idx = lib.indexed
      ? (lib.stale ? '<span class="pill st-expired">索引落后</span>' : '<span class="pill st-ok">就绪</span>')
      : '<span class="pill st-revoked">未建索引</span>';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(lib.name)}</span></td>` +
      `<td class="detail-cell">${esc(lib.description || '')}</td>` +
      `<td>${lib.doc_count}${lib.chunks ? ` · ${lib.chunks} 块` : ''}</td>` +
      `<td>${idx}${lib.has_vec ? ' <span class="muted">· 向量</span>' : ''}</td>` +
      `<td class="detail-cell">${esc((lib.packs || []).join('、') || '—')}</td>`;
    tb.appendChild(tr);
  }
  $('kbMineEmpty').style.display = libs.length ? 'none' : '';
}
function fmtBytes(n) {
  const v = Number(n) || 0;
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / 1024 / 1024).toFixed(1)} MB`;
}
async function loadKb() {
  applyKbRoleView();
  if (!kbIsAdmin()) { await loadKbMine(); return; }
  const { ok, status, data } = await api('/api/admin/kb');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('需要管理员角色'); return; }
  if (!ok) { toast('加载知识库列表失败'); return; }
  kbList = data.libraries || [];
  renderKb(data);
}
function renderKb(data) {
  const libs = data.libraries || [];
  const tb = $('kbRows');
  tb.innerHTML = '';
  for (const lib of libs) {
    const idx = lib.index || {};
    const meta = idx.meta || {};
    const scopeText = (lib.packs || []).map(p =>
      `${p.name}（${p.enabled ? '启用' : (p.status === 'ok' ? '已停用' : '异常')}）` +
      ` 角色:${(p.allowed_roles || []).join('/') || '不限'}` +
      ` 部门:${(p.allowed_departments || []).join('/') || '不限'}`).join('；') ||
      '无包声明（孤立库，检索不可用）';
    const statePill = lib.status === 'ok'
      ? '<span class="pill st-ok">就绪</span>'
      : (lib.status === 'empty'
        ? '<span class="pill st-expired">空库</span>'
        : `<span class="pill st-expired" title="${esc((idx.stale_docs || []).join('、'))}">${esc(lib.status_text)}</span>`);
    const indexText = idx.exists ? `${meta.n_chunks ?? '—'} 块 · ${fmtBytes(idx.size)}` : '未建索引';
    const vecText = idx.exists ? (meta.has_vec ? `有 · ${meta.dim} 维` : '仅 BM25') : '—';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(lib.name)}</span></td>` +
      `<td>${lib.doc_count}</td>` +
      `<td>${esc(indexText)}</td>` +
      `<td>${esc(vecText)}</td>` +
      `<td>${idx.mtime ? fmtTime(idx.mtime) : '—'}</td>` +
      `<td class="detail-cell" title="${esc(scopeText)}">${esc(scopeText)}</td>` +
      `<td>${statePill}</td>` +
      `<td><div class="ops">` +
        `<button class="btn sm" data-kbdocs="${esc(lib.name)}">文档</button>` +
        `<button class="btn ghost sm" data-kbrebuild="${esc(lib.name)}">重建索引</button>` +
      `</div></td>`;
    tb.appendChild(tr);
  }
  $('kbEmpty').style.display = libs.length ? 'none' : '';
  const missing = data.declared_missing || [];
  $('kbCount').textContent = `共 ${libs.length} 个知识库` +
    (missing.length ? ` · ${missing.length} 个声明库目录缺失（${missing.join('、')}）` : '');
  kbList._packs = Object.fromEntries((data.scope_packs || []).map(p => [p.name, p]));
  renderKbPacks(data.scope_packs || []);
  if (kbSelected && !libs.some(l => l.name === kbSelected)) kbSelected = '';
  if (kbSelected) renderKbDocs();
  else {
    $('kbDocRows').innerHTML = '';
    $('kbDocTitle').textContent = '';
    $('kbDocEmpty').style.display = '';
  }
}
function renderKbPacks(packs) {
  const tb = $('kbPackRows');
  tb.innerHTML = '';
  for (const p of packs) {
    const roles = (p.allowed_roles || []).join('、') || '不限';
    const depts = (p.allowed_departments || []).join('、') || '不限';
    const kbs = (p.knowledge_bases || []).join('、') || '—';
    const st = p.status === 'ok'
      ? (p.enabled ? '<span class="pill st-ok">已启用</span>' : '<span class="pill st-revoked">已停用</span>')
      : '<span class="pill st-revoked" title="' + esc(p.error || '') + '">异常</span>';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(p.name)}</span></td>` +
      `<td>${st}</td>` +
      `<td class="detail-cell">${esc(kbs)}</td>` +
      `<td class="detail-cell">${esc(roles)}</td>` +
      `<td class="detail-cell">${esc(depts)}</td>` +
      `<td><div class="ops"><button class="btn sm" data-kbscope="${esc(p.name)}">编辑授权</button></div></td>`;
    tb.appendChild(tr);
  }
}
function renderKbDocs() {
  const lib = kbList.find(l => l.name === kbSelected);
  const tb = $('kbDocRows');
  tb.innerHTML = '';
  if (!lib) return;
  $('kbDocTitle').textContent = `— ${lib.name}（${lib.doc_count} 份文档）`;
  for (const d of lib.docs || []) {
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(d.name)}</span></td>` +
      `<td>${fmtBytes(d.size)}</td>` +
      `<td>${d.chunks ? d.chunks + ' 块' : '—'}</td>` +
      `<td>${fmtTime(d.mtime)}</td>` +
      `<td><div class="ops">` +
        `<button class="btn ghost sm" data-kbpreview="${esc(d.name)}">预览</button>` +
        `<button class="btn ghost sm" data-kbraw="${esc(d.name)}">下载</button>` +
        `<button class="btn sm" data-kbchunks="${esc(d.name)}">分块</button>` +
        `<button class="btn ghost sm danger-text" data-kbdocdel="${esc(d.name)}">删除</button>` +
      `</div></td>`;
    tb.appendChild(tr);
  }
  $('kbDocEmpty').style.display = (lib.docs || []).length ? 'none' : '';
  if (!(lib.docs || []).length) $('kbDocEmpty').textContent = '该库暂无文档 / 选择文件后点击「上传到所选库」';
}
async function rebuildKb(name) {
  if (!name) { toast('请先在列表点击「文档」选择知识库'); return; }
  toast(`正在重建「${name}」索引…`);
  const { ok, status, data } = await api(`/api/admin/kb/${encodeURIComponent(name)}/rebuild`, { method: 'POST' });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast(data.error || '重建索引失败'); return; }
  const r = data.rebuild || {};
  if (r.skipped) toast(`「${name}」没有可入库文档，未生成索引`);
  else {
    const failed = (r.failed || []).length;
    toast(`「${name}」索引已重建：${r.docs} 份文档 / ${r.chunks} 块` +
      (failed ? ` · ${failed} 份失败` : '') + ` · ${r.elapsed_ms}ms`);
  }
  loadKb();
}
$('kbRefresh').onclick = loadKb;
$('kbCreateBtn').onclick = async () => {
  const name = $('kbNewName').value.trim().toLowerCase();
  if (!name) { toast('请输入库名'); return; }
  const { ok, status, data } = await api('/api/admin/kb', { method: 'POST', body: JSON.stringify({ name }) });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast(data.error || '新建知识库失败'); return; }
  $('kbNewName').value = '';
  toast(data.message || `知识库「${name}」已创建`);
  kbSelected = name;
  loadKb();
};
$('kbDocUpload').onclick = async () => {
  if (!kbSelected) { toast('请先在列表点击「文档」选择目标知识库'); return; }
  const file = $('kbDocFile').files[0];
  if (!file) { toast('请先选择要上传的文档'); return; }
  toast(`正在上传并重建「${kbSelected}」索引…`);
  const r = await fetch(`/api/admin/kb/${encodeURIComponent(kbSelected)}/docs?doc=${encodeURIComponent(file.name)}`, {
    method: 'POST', headers: authHdr({ 'Content-Type': 'application/octet-stream' }), body: file
  });
  let d = {};
  try { d = await r.json(); } catch (e) {}
  if (r.status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!r.ok) { toast(d.error || '上传失败'); return; }
  $('kbDocFile').value = '';
  const rb = d.rebuild || {};
  toast(`「${d.doc}」已入库` + (rb.skipped ? '' : `（${rb.chunks} 块，${rb.elapsed_ms}ms）`) +
    ((rb.failed || []).length ? ` · ${rb.failed.length} 份解析失败` : ''));
  loadKb();
};
$('kbRebuildBtn').onclick = () => rebuildKb(kbSelected);
$('kbRows').addEventListener('click', async e => {
  const docsBtn = e.target.closest('button[data-kbdocs]');
  const rebuildBtn = e.target.closest('button[data-kbrebuild]');
  if (docsBtn) {
    kbSelected = docsBtn.dataset.kbdocs;
    $('kbDocEmpty').textContent = '';
    renderKbDocs();
    const docsCard = $('kbDocTitle').closest('.card');
    if (docsCard) revealInView(docsCard);
    $('kbSearchRows').innerHTML = '';
    $('kbSearchResult').style.display = '';
    $('kbSearchResult').textContent = `在「${kbSelected}」上检索：输入问题后点击「检索」`;
    return;
  }
  if (rebuildBtn) { rebuildKb(rebuildBtn.dataset.kbrebuild); }
});
$('kbDocRows').addEventListener('click', async e => {
  const previewBtn = e.target.closest('button[data-kbpreview]');
  if (previewBtn && kbSelected) {
    const p = new URLSearchParams({ kb: kbSelected, doc: previewBtn.dataset.kbpreview, kind: 'full' });
    window.open('/api/kb/source?' + p.toString(), '_blank', 'noopener');
    return;
  }
  const rawBtn = e.target.closest('button[data-kbraw]');
  if (rawBtn && kbSelected) { kbDownload(rawBtn.dataset.kbraw); return; }
  const chunkBtn = e.target.closest('button[data-kbchunks]');
  if (chunkBtn) { kbShowChunks(chunkBtn.dataset.kbchunks); return; }
  const delBtn = e.target.closest('button[data-kbdocdel]');
  if (!delBtn || !kbSelected) return;
  const doc = delBtn.dataset.kbdocdel;
  if (!confirm(`从知识库「${kbSelected}」删除文档「${doc}」并重建索引？此操作不可恢复。`)) return;
  const { ok, status, data } = await api(
    `/api/admin/kb/${encodeURIComponent(kbSelected)}/docs/${encodeURIComponent(doc)}`, { method: 'DELETE' });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast(data.error || '删除失败'); return; }
  toast(`「${doc}」已删除并重建索引`);
  loadKb();
});

/* ---- 原文件下载（v0.81）：pak- Key 走 fetch + blob，Cookie 身份同样适用 ---- */
async function kbDownload(doc) {
  const p = new URLSearchParams({ kb: kbSelected, doc, kind: 'raw' });
  try {
    const r = await fetch('/api/kb/source?' + p.toString(), { headers: authHdr() });
    if (r.status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (!r.ok) { toast(`下载失败（${r.status}）`); return; }
    const blob = await r.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = doc;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  } catch (e) { toast('下载失败，请稍后重试'); }
}

/* ---- 检索预览（v0.80）：BM25 / 向量双通道排名 + RRF 融合 ---- */
function pct(x) {
  const v = Number(x);
  return Number.isFinite(v) ? v.toFixed(4) : '—';
}
function anchorText(a) {
  if (!a || !a.kind) return '无锚点';
  const kind = { line: '行', para: '段', page: '页', sheet: '表' }[a.kind] || a.kind;
  if (a.b !== null && a.b !== undefined) return `${kind} ${a.a}-${a.b}`;
  if (a.sheet) return `${kind} ${a.sheet}`;
  return `${kind} ${a.a ?? '—'}`;
}
function renderKbSearch(data) {
  const tb = $('kbSearchRows');
  tb.innerHTML = '';
  const fused = data.fused || [];
  const modeText = { hybrid: '双通道融合', bm25: '仅 BM25（无向量命中）', vector: '仅向量', empty: '无命中' }[data.mode] || data.mode;
  $('kbSearchMode').textContent = `${modeText} · 分词 ${(data.terms || []).length} 项 · ${data.elapsed_ms}ms`;
  for (const hit of fused) {
    const tr = document.createElement('tr');
    const bm = hit.bm25_rank ? `#${hit.bm25_rank}（${pct(hit.bm25_score)}）` : '—';
    const vc = hit.vector_rank ? `#${hit.vector_rank}（${pct(hit.vector_score)}）` : '—';
    tr.innerHTML =
      `<td>${hit.rank}</td>` +
      `<td><span class="uname">${pct(hit.rrf)}</span></td>` +
      `<td>${esc(bm)}</td>` +
      `<td>${esc(vc)}</td>` +
      `<td class="detail-cell" title="${esc(hit.doc + ' · ' + hit.heading + ' · ' + anchorText(hit.anchor))}">${esc(hit.doc)} · ${esc(hit.heading || '（无章节）')}<br><span class="muted">${esc(anchorText(hit.anchor))}</span></td>` +
      `<td class="detail-cell">${esc(hit.snippet || '')}</td>`;
    tb.appendChild(tr);
  }
  const empty = $('kbSearchResult');
  empty.style.display = fused.length ? 'none' : '';
  if (!fused.length) {
    empty.textContent = data.vector_error
      ? `无命中；向量通道不可用（${data.vector_error}），已退化为 BM25`
      : '无命中 / 换用更口语化的关键词或确认该库已建索引';
  }
}
async function kbSearch() {
  if (!kbSelected) { toast('请先在库列表点击「文档」选择知识库'); return; }
  const q = $('kbSearchQ').value.trim();
  if (!q) { toast('请输入检索词'); return; }
  const topK = $('kbSearchTopK').value || '5';
  const asRole = $('kbAsRole').value;
  const asDept = $('kbAsDept').value.trim();
  if (asDept && !asRole) { toast('模拟部门需同时选择模拟角色'); return; }
  const qs = new URLSearchParams({ q, top_k: topK });
  if (asRole) qs.set('as_role', asRole);
  if (asDept) qs.set('as_department', asDept);
  const { ok, status, data } = await api(
    `/api/admin/kb/${encodeURIComponent(kbSelected)}/search?${qs.toString()}`);
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast(data.error || '检索失败'); return; }
  renderKbSearch(data);
  renderKbAccess(data.access);
}
/* ---- 按包视角模拟（v0.81）：把 RBAC 判定链摊开给运维看 ---- */
function renderKbAccess(access) {
  const box = $('kbAccessReport');
  if (!access) { box.style.display = 'none'; box.innerHTML = ''; return; }
  box.style.display = '';
  const head = access.mode === 'open'
    ? '<span class="pill st-ok">放行</span> 开放模式：认证关闭，不做身份判定'
    : (access.allowed
      ? `<span class="pill st-ok">放行</span> ${esc(access.reason)}`
      : `<span class="pill st-revoked">拒绝</span> ${esc(access.reason)}`);
  const rows = (access.packs || []).map(p => {
    const role = p.role_denied ? `<span class="pill st-revoked">拒绝</span> ${esc(p.role_denied)}` : '<span class="pill st-ok">通过</span>';
    const dept = p.denied && p.denied !== p.role_denied
      ? `<span class="pill st-revoked">拒绝</span> ${esc(p.denied)}`
      : (p.allowed ? '<span class="pill st-ok">通过</span>' : '—');
    return `<tr><td><span class="uname">${esc(p.pack)}</span></td>` +
      `<td>${esc((p.allowed_roles || []).join('、') || '不限')}</td>` +
      `<td>${esc((p.allowed_departments || []).join('、') || '不限')}</td>` +
      `<td>${role}</td><td>${dept}</td>` +
      `<td>${p.allowed ? '<span class="pill st-ok">可见</span>' : '<span class="pill st-revoked">不可见</span>'}</td></tr>`;
  }).join('');
  box.innerHTML = `<div style="margin-bottom:6px">${head}</div>` +
    (rows ? '<div class="table-wrap" tabindex="0" aria-label="模拟身份的授权判定"><table>' +
      '<thead><tr><th>声明包</th><th>允许角色</th><th>允许部门</th><th>角色判定</th><th>部门判定</th><th>结果</th></tr></thead>' +
      `<tbody>${rows}</tbody></table></div>` : '');
}
$('kbSearchBtn').onclick = kbSearch;
$('kbSearchQ').addEventListener('keydown', e => { if (e.key === 'Enter') kbSearch(); });

/* ---- 分块明细（v0.80）：核对切分边界、锚点与向量覆盖 ---- */
async function kbShowChunks(doc) {
  if (!kbSelected) { toast('请先选择知识库'); return; }
  const { ok, status, data } = await api(
    `/api/admin/kb/${encodeURIComponent(kbSelected)}/chunks?doc=${encodeURIComponent(doc)}&limit=100`);
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast(data.error || '读取分块失败'); return; }
  $('kbChunkTitle').firstChild.textContent = `「${data.doc}」分块明细 `;
  $('kbChunkMeta').textContent =
    `共 ${data.total} 块，本页 ${data.chunks.length} 块（最多 100 块）· ` +
    `库「${data.kb}」· 核对切分边界与出处锚点`;
  const body = $('kbChunkBody');
  body.innerHTML = '';
  for (const c of data.chunks) {
    const box = document.createElement('div');
    box.className = 'chunk-card';
    box.innerHTML =
      `<div class="chunk-meta">` +
      `#${c.i} · ${esc(c.heading || '（无章节）')} · ${c.chars} 字 · ` +
      `${esc(anchorText(c.anchor))} · ${c.has_vec ? '有向量' : '无向量'}</div>` +
      `<div class="chunk-content">${esc(c.content)}</div>`;
    body.appendChild(box);
  }
  openModal('kbChunkMask');
}

/* ---- ZIP 批量导入（v0.80）---- */
async function kbImport() {
  if (!kbSelected) { toast('请先在库列表点击「文档」选择目标知识库'); return; }
  const file = $('kbImportFile').files[0];
  if (!file) { toast('请先选择 zip 文件'); return; }
  const overwrite = $('kbImportOverwrite').checked ? 1 : 0;
  toast(`正在导入「${file.name}」并重建「${kbSelected}」索引…`);
  const r = await fetch(
    `/api/admin/kb/${encodeURIComponent(kbSelected)}/import?overwrite=${overwrite}`,
    { method: 'POST', headers: authHdr({ 'Content-Type': 'application/zip' }), body: file });
  let d = {};
  try { d = await r.json(); } catch (e) {}
  if (r.status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!r.ok) { toast(d.error || '导入失败'); return; }
  $('kbImportFile').value = '';
  const rb = d.rebuild || {};
  const result = $('kbImportResult');
  result.style.display = '';
  const skipped = d.skipped || [];
  const conflicts = d.conflicts || [];
  result.innerHTML =
    `已导入 <strong>${d.imported.length}</strong> 份（${fmtBytes(d.bytes)}）` +
    (skipped.length ? ` · 跳过 ${skipped.length} 份` : '') +
    (conflicts.length ? ` · 同名未覆盖 ${conflicts.length} 份` : '') +
    (rb.skipped ? '' : ` · 索引 ${rb.chunks} 块 / ${rb.elapsed_ms}ms`) +
    (skipped.length || conflicts.length
      ? `<br><span class="muted">${esc([...skipped, ...conflicts]
          .map(x => `${x.name}：${x.reason}`).slice(0, 12).join('；'))}</span>`
      : '');
  toast(`「${kbSelected}」已导入 ${d.imported.length} 份文档并重建索引`);
  loadKb();
}
$('kbImportBtn').onclick = kbImport;

function openKbScope(pack) {
  kbScopePack = pack.name;
  $('kbScopePack').textContent = `领域包「${pack.name}」：授权维度为角色 + 部门 AND（未配置的维度放行）`;
  $('kbScopeKbs').value = (pack.knowledge_bases || []).join(', ');
  $('kbScopeDepts').value = (pack.allowed_departments || []).join(', ');
  const roles = pack.allowed_roles || [];
  $('kbScopeRoles').querySelectorAll('input[type=checkbox]').forEach(cb => { cb.checked = roles.includes(cb.value); });
  $('kbScopeErr').textContent = '';
  openModal('kbScopeMask');
}
function splitList(v) {
  return String(v || '').split(/[,，\n]/).map(s => s.trim()).filter(Boolean);
}
$('kbPackRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-kbscope]');
  if (!btn) return;
  const pack = kbList._packs && kbList._packs[btn.dataset.kbscope];
  if (pack) openKbScope(pack);
  else loadKb().then(() => { const p = kbList._packs && kbList._packs[btn.dataset.kbscope]; if (p) openKbScope(p); });
});
$('kbScopeOk').onclick = async () => {
  const roles = [...$('kbScopeRoles').querySelectorAll('input[type=checkbox]')].filter(cb => cb.checked).map(cb => cb.value);
  const body = {
    knowledge_bases: splitList($('kbScopeKbs').value),
    allowed_roles: roles,
    allowed_departments: splitList($('kbScopeDepts').value),
  };
  const { ok, status, data } = await api(
    `/api/admin/packs/${encodeURIComponent(kbScopePack)}/scope`, { method: 'PUT', body: JSON.stringify(body) });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { $('kbScopeErr').textContent = data.error || '保存失败'; return; }
  closeModal('kbScopeMask');
  toast(data.message || '授权已更新');
  loadKb();
};

/* ================= 企业连接器（v0.31.0）：只读注册表 ================= */
async function loadConnectors() {
  const { ok, status, data } = await api('/api/connectors');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载连接器列表失败'); return; }
  renderConnectors(data.connectors || [], data.enabled !== false);
}
function renderConnectors(rows, globalEnabled) {
  const tb = $('connectorRows');
  tb.innerHTML = '';
  for (const c of rows) {
    const typePill = c.type === 'http'
      ? '<span class="pill role-admin">http</span>'
      : '<span class="pill">mcp</span>';
    const roles = (c.allowed_roles || []).join('、') || '全部角色';
    const depts = (c.allowed_departments || []).join('、');
    const scope = depts ? `${roles} · ${depts}` : roles;
    const tools = (c.tools || []).join('、') || '—';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(c.name)}</span></td>` +
      `<td>${typePill}</td>` +
      `<td>${c.enabled
        ? '<span class="pill st-ok">已启用</span>'
        : '<span class="pill st-revoked">已停用</span>'}</td>` +
      `<td>${c.inbound
        ? '<span class="pill st-expired">入站开启</span>'
        : '<span class="muted">—</span>'}</td>` +
      `<td class="detail-cell" title="${esc(tools)}">${esc(tools)}</td>` +
      `<td class="detail-cell" title="${esc(scope)}">${esc(scope)}</td>` +
      `<td class="detail-cell" title="${esc(c.description)}">${esc(c.description || '—')}</td>`;
    tb.appendChild(tr);
  }
  $('connectorCount').textContent = `共 ${rows.length} 个连接器`;
  $('connectorGlobal').innerHTML = globalEnabled
    ? '全局开关 <strong style="color:var(--success)">已开启</strong>（CONNECTORS_ENABLED=true）'
    : '全局开关 <strong style="color:var(--danger)">已关闭</strong>（CONNECTORS_ENABLED=false，所有连接器均不加载）';
}
$('connectorRefresh').onclick = loadConnectors;

/* ================= 用量报表（v0.32.0）：总量 / 按用户 / 按部门 ================= */
function usageStat(label, value, hint) {
  return `<div class="stat"><div class="k">${esc(label)}</div>` +
    `<div class="v">${esc(value)}</div>` +
    (hint ? `<div class="k" style="margin-top:4px">${esc(hint)}</div>` : '') + '</div>';
}
async function loadUsage() {
  const days = usageDaysParam();
  const q = days ? `?days=${days}` : '';
  const [total, dept] = await Promise.all([
    api('/api/usage' + q),
    api('/api/usage/departments' + q),
  ]);
  if (total.status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!total.ok) { toast('加载用量报表失败'); return; }
  // 部门视图对 user 角色是 403：隐藏整块与导出按钮，不做任何降级猜测
  const deptAllowed = dept.ok && dept.data && Array.isArray(dept.data.by_department);
  $('usageDeptBlock').style.display = deptAllowed ? '' : 'none';
  $('usageExport').style.display = deptAllowed ? '' : 'none';
  renderUsage(total.data || {}, deptAllowed ? dept.data.by_department : []);
}
function renderUsage(summary, departments) {
  const t = summary.total || {};
  const scope = usageDaysParam() ? `近 ${usageDaysParam()} 天` : '全部时间';
  $('usageStats').innerHTML =
    usageStat('调用次数', fmtInt(t.calls), scope) +
    usageStat('输入 tokens', fmtInt(t.prompt_tokens), scope) +
    usageStat('输出 tokens', fmtInt(t.completion_tokens), scope) +
    usageStat('总 tokens', fmtInt(t.total_tokens), scope) +
    usageStat('折算金额（元）', fmtCost(t.total_cost), '未配单价的调用不计入');

  const users = summary.by_user || [];
  const ub = $('usageUserRows');
  ub.innerHTML = '';
  for (const u of users) {
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(u.user_id || '—')}</span></td>` +
      `<td class="num">${fmtInt(u.calls)}</td>` +
      `<td class="num">${fmtInt(u.prompt_tokens)}</td>` +
      `<td class="num">${fmtInt(u.completion_tokens)}</td>` +
      `<td class="num">${fmtInt(u.total_tokens)}</td>` +
      `<td class="num">${fmtCost(u.total_cost)}</td>`;
    ub.appendChild(tr);
  }
  $('usageUserEmpty').style.display = users.length ? 'none' : 'block';

  const db = $('usageDeptRows');
  db.innerHTML = '';
  for (const d of departments) {
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(d.department || '未分配')}</span></td>` +
      `<td class="num">${fmtInt(d.calls)}</td>` +
      `<td class="num">${fmtInt(d.prompt_tokens)}</td>` +
      `<td class="num">${fmtInt(d.completion_tokens)}</td>` +
      `<td class="num">${fmtInt(d.total_tokens)}</td>` +
      `<td class="num">${fmtCost(d.total_cost)}</td>`;
    db.appendChild(tr);
  }
  $('usageDeptEmpty').style.display = departments.length ? 'none' : 'block';
  $('usageCount').textContent = `${scope} · ${users.length} 个用户`;
}
$('usageDays').onchange = loadUsage;
$('usageRefresh').onclick = loadUsage;
$('usageExport').onclick = () => {
  const days = usageDaysParam();
  const url = '/api/usage/departments.csv' + (days ? `?days=${days}` : '');
  fetch(url, { headers: authHdr() }).then(r => {
    if (!r.ok) throw new Error(r.status);
    // 文件名以服务端 Content-Disposition 为准（本地时区日期，避免 UTC 跨日偏差）
    const cd = r.headers.get('Content-Disposition') || '';
    const m = /filename="?([^";]+)"?/i.exec(cd);
    return r.blob().then(b => ({ b, name: m ? m[1] : '' }));
  }).then(({ b, name }) => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(b);
    a.download = name || `usage-departments-${new Date().toISOString().slice(0, 10).replace(/-/g, '')}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  }).catch(() => toast('导出失败（需要管理角色，或登录已过期）'));
};

/* ================= 包市场（v0.32.0）：索引浏览 + 取包 ================= */
function fmtSize(n) {
  const v = Number(n || 0);
  if (v >= 1024 * 1024) return `${(v / 1024 / 1024).toFixed(1)} MB`;
  if (v >= 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${v} B`;
}
async function loadMarket() {
  const { ok, status, data } = await api('/api/pack-market/index');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载包市场索引失败'); return; }
  renderMarket(data.packages || []);
}
function renderMarket(packages) {
  const tb = $('marketRows');
  tb.innerHTML = '';
  for (const p of packages) {
    const bad = p.sha256_status === 'mismatch';
    const digest = String(p.sha256 || '');
    const short = digest ? `${digest.slice(0, 12)}…` : '—';
    const ops = bad
      ? '<span class="muted" style="font-size:12px">校验失败，禁止下载</span>'
      : `<button class="btn sm" data-zip="${esc(p.zip)}" data-name="${esc(p.name)}">下载</button>` +
        `<button class="btn primary sm" data-install="${esc(p.name)}" data-ver="${esc(p.version || '')}">安装</button>`;
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(p.name || '—')}</span>` +
      (bad ? ' <span class="pill st-revoked">校验失败</span>' : '') + '</td>' +
      `<td>${esc(p.version || '—')}</td>` +
      `<td class="detail-cell" title="${esc(p.description)}">${esc(p.description || '—')}</td>` +
      `<td class="num nowrap">${fmtSize(p.size)}</td>` +
      `<td class="mono" title="${esc(digest)}">${esc(short)}</td>` +
      `<td><div class="ops">${ops}</div></td>`;
    tb.appendChild(tr);
  }
  $('marketEmpty').style.display = packages.length ? 'none' : 'block';
  $('marketCount').textContent = `共 ${packages.length} 个包`;
}
$('marketRefresh').onclick = loadMarket;
$('marketRows').addEventListener('click', async e => {
  const dlBtn = e.target.closest('button[data-zip]');
  const insBtn = e.target.closest('button[data-install]');
  if (insBtn) {
    const name = insBtn.dataset.install;
    const version = insBtn.dataset.ver || '';
    if (!confirm(`安装会把「${name}${version ? ' ' + version : ''}」的代码写入 packs/ 并立即可被模型调用。确认安装？`)) return;
    insBtn.disabled = true;
    const { ok, status, data } = await api('/api/admin/pack-market/install', {
      method: 'POST', body: JSON.stringify({ name, version }),
    });
    insBtn.disabled = false;
    if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (status === 403) { toast('需要管理员角色'); return; }
    if (!ok) { toast(data.message || data.error || '安装失败'); return; }
    toast(`「${name}」已安装，下一轮对话生效`);
    alert(data.message || '');
    return;
  }
  if (!dlBtn) return;
  const zip = dlBtn.dataset.zip;
  dlBtn.disabled = true;
  fetch('/api/pack-market/files/' + encodeURIComponent(zip), { headers: authHdr() })
    .then(r => { if (!r.ok) throw new Error(r.status); return r.blob(); })
    .then(b => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(b);
      a.download = zip;
      a.click();
      URL.revokeObjectURL(a.href);
      toast(`已下载 ${zip}`);
    })
    .catch(() => toast('下载失败（无权限或文件已移除）'))
    .finally(() => { dlBtn.disabled = false; });
});

/* ================= 流程实例（v0.32.0）：待办处置 + 节点时间线 ================= */
const FLOW_STATUS_TEXT = {
  pending: '未开始', running: '处理中', waiting: '等待处理',
  approved: '已同意', completed: '已完成', rejected: '已驳回',
  failed: '失败', aborted: '已中止'
};
const INSTANCE_PILL = {
  running: ['st-running', '进行中'], completed: ['st-done', '已完成'],
  rejected: ['st-bad', '已驳回'], failed: ['st-bad', '失败'],
  aborted: ['st-expired', '已中止']
};
function flowStatusText(status) {
  return FLOW_STATUS_TEXT[status] || status || '未知';
}
function flowDecisionText(decision) {
  return ({ approve: '同意', reject: '驳回', submit: '提交完成' })[decision] || '';
}
function stepBrief(step) {
  const text = String((step && (step.description || step.step_id)) || '').trim();
  if (!text) return '当前步骤';
  const first = text.split(/[，,、；;。\n]/).map(s => s.trim()).filter(Boolean)[0] || text;
  return first.length > 48 ? `${first.slice(0, 48)}…` : first;
}
async function loadInstances() {
  const [pending, instances] = await Promise.all([
    api('/api/workflow-tasks/pending'),
    api('/api/workflow-tasks/instances?limit=50'),
  ]);
  if (pending.status === 401 || instances.status === 401) {
    auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return;
  }
  if (pending.status === 400 || instances.status === 400) {
    toast('开放模式无用户体系，人工任务不可用'); return;
  }
  if (!instances.ok) { toast('加载流程实例失败'); return; }
  renderPending(pending.ok ? pending.data.tasks || [] : []);
  renderInstances(instances.data.instances || []);
}
function renderPending(tasks) {
  const tb = $('pendingRows');
  tb.innerHTML = '';
  for (const t of tasks) {
    const ops = t.assigned
      ? '<button class="btn sm" data-task="' + esc(t.task_id) + '" data-action="approve">同意</button>' +
        '<button class="btn sm ghost danger-text" data-task="' + esc(t.task_id) + '" data-action="reject">驳回</button>' +
        '<button class="btn sm ghost" data-task="' + esc(t.task_id) + '" data-action="submit">提交完成</button>'
      : '<span class="muted" style="font-size:12px">非本人任务</span>';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><span class="uname">${esc(t.workflow_name || '流程')}</span></td>` +
      `<td class="detail-cell" title="${esc(t.step_id)}">${esc(t.step_description || t.step_id)}</td>` +
      `<td class="detail-cell" title="${esc(t.request)}">${esc(t.request || '—')}</td>` +
      `<td class="nowrap">${fmtTime(t.created_at)}</td>` +
      `<td>${t.assigned ? '<span class="pill st-ok">本人</span>' : '<span class="muted">他人</span>'}</td>` +
      `<td><div class="ops">${ops}</div></td>`;
    tb.appendChild(tr);
  }
  $('pendingEmpty').style.display = tasks.length ? 'none' : 'block';
}
function renderInstances(flows) {
  const tb = $('instanceRows');
  tb.innerHTML = '';
  for (const f of flows) {
    const [cls, text] = INSTANCE_PILL[f.status] || ['', f.status || '未知'];
    const done = (f.steps || []).filter(s =>
      ['completed', 'approved', 'rejected', 'failed'].includes(s.status)).length;
    const progress = `${done}/${f.total_steps || (f.steps || []).length}`;
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="mono">${esc(f.instance_id || '—')}</td>` +
      `<td class="detail-cell" title="${esc(f.definition_name)}">${esc(f.definition_name || '—')}</td>` +
      `<td><span class="pill ${cls}">${esc(text)}</span></td>` +
      `<td>${esc(f.initiator || '—')}${f.department ? ` <span class="muted">· ${esc(f.department)}</span>` : ''}</td>` +
      `<td class="num nowrap">${esc(progress)}</td>` +
      `<td class="nowrap">${fmtTime(f.started_at)}</td>` +
      `<td class="nowrap">${fmtTime(f.finished_at)}</td>` +
      `<td><button class="btn sm ghost" data-instance="${esc(f.instance_id)}">查看</button></td>`;
    tb.appendChild(tr);
  }
  $('instanceEmpty').style.display = flows.length ? 'none' : 'block';
  $('instanceCount').textContent = `共 ${flows.length} 个实例`;
}
function renderFlowCard(flow) {
  const box = $('instanceDetail');
  box.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'detail-head';
  const title = document.createElement('h3');
  title.textContent = `${flow.definition_name || '流程'} · ${flowStatusText(flow.status)}`;
  const close = document.createElement('button');
  close.className = 'btn sm ghost';
  close.textContent = '收起';
  close.onclick = () => { box.innerHTML = ''; };
  head.append(title, close);
  box.appendChild(head);

  const card = document.createElement('details');
  card.className = 'flow-card';
  card.open = true;
  const summary = document.createElement('summary');
  summary.textContent = `实例 ${flow.instance_id || '未知'}`;
  card.appendChild(summary);

  const meta = document.createElement('div');
  meta.className = 'flow-instance-meta';
  const bits = [
    `发起人 ${flow.initiator || '未知'}${flow.department ? `（${flow.department}）` : ''}`,
    flow.started_at ? `开始 ${fmtTime(flow.started_at)}` : '',
    flow.finished_at ? `结束 ${fmtTime(flow.finished_at)}` : '',
    flow.trigger_source ? `触发 ${flow.trigger_source}` : '',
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
  box.appendChild(card);
  revealInView(box);
}
async function showInstanceDetail(instanceId) {
  const { ok, status, data } = await api(
    '/api/workflow-tasks/instances/' + encodeURIComponent(instanceId));
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast(data.detail || '加载实例详情失败'); return; }
  renderFlowCard(data);
}
async function completeTask(taskId, action) {
  const label = { approve: '同意', reject: '驳回', submit: '提交完成' }[action] || action;
  if (!confirm(`确认对任务 ${taskId} 执行「${label}」？`)) return;
  const { ok, status, data } = await api(
    `/api/workflow-tasks/${encodeURIComponent(taskId)}/complete`,
    { method: 'POST', body: JSON.stringify({ action, comment: '', attachments: [] }) });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast(data.detail || data.error || '操作失败'); return; }
  toast(`已${label}`);
  loadInstances();
}
$('instanceRefresh').onclick = loadInstances;
$('pendingRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-task]');
  if (!btn) return;
  completeTask(btn.dataset.task, btn.dataset.action);
});
$('instanceRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-instance]');
  if (!btn) return;
  showInstanceDetail(btn.dataset.instance);
});

/* ================= 代码沙箱（v0.31.0）：状态 + 依赖预演 + 重建 ================= */
const EXEC_MODE_TEXT = {
  local: '主进程直跑（无隔离）',
  sandbox: '沙箱容器（已隔离）',
  'sandbox-down': '沙箱不可达（工具不可用）',
  auto: '自动（沙箱优先，不可达回退主进程）',
};
function renderSandboxMode() {
  if (!$('sandboxMode')) return;
  if (!lastHealth) { $('sandboxMode').textContent = '执行模式：—'; return; }
  const mode = lastHealth.custom_tools_exec || '—';
  const auto = lastHealth.sandbox_auto_build ? '开' : '关';
  $('sandboxMode').textContent =
    `执行模式：${EXEC_MODE_TEXT[mode] || mode} · 启动时自动构建：${auto}`;
}
async function runSandboxRebuild(dryRun) {
  if (!dryRun) {
    const okGo = confirm('重建沙箱镜像会重新拉取 pip 依赖并重启 poc-sandbox 容器，期间工具调用会短暂中断。继续？');
    if (!okGo) return;
  }
  const btn = dryRun ? $('sandboxDryRun') : $('sandboxRebuild');
  btn.disabled = true;
  const { ok, status, data } = await api('/api/admin/sandbox/rebuild', {
    method: 'POST',
    body: JSON.stringify({ dry_run: !!dryRun, recreate: true })
  });
  btn.disabled = false;
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('需要管理员角色'); return; }
  renderSandboxResult(data);
  if (!ok) { toast(data.message || '沙箱操作失败'); return; }
  toast(dryRun ? '依赖清单已生成（未构建）' : '沙箱镜像已重建');
}
function renderSandboxResult(d) {
  const box = $('sandboxResult');
  const good = d.status === 'ok';
  const strip = good ? 'warn-strip' : 'danger-strip';
  const head = good
    ? `<span class="pill st-ok">成功</span>`
    : `<span class="pill st-revoked">失败</span>`;
  const mods = d.modules || [];
  let html = `<div class="${strip}" style="margin-top:0">` +
    `<div class="result-head">${head}<strong>${esc(d.message || '')}</strong></div>` +
    `<div style="margin-top:6px">镜像 <code>${esc(d.image || '—')}</code> · ` +
    `依赖 ${mods.length} 个 · 清单 <code>${esc(d.requirements_file || '—')}</code></div>` +
    `</div>`;
  if (d.output) {
    const tail = String(d.output).slice(-4000);
    html += `<pre>${esc(tail)}</pre>`;
  }
  box.innerHTML = html;
  const tb = $('sandboxModuleRows');
  tb.innerHTML = '';
  const declared = d.declared_by || {};
  for (const m of mods) {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td><code>${esc(m)}</code></td>` +
      `<td class="detail-cell" title="${esc((declared[m] || []).join('、'))}">` +
      `${esc((declared[m] || []).join('、') || '—')}</td>`;
    tb.appendChild(tr);
  }
}
$('sandboxDryRun').onclick = () => runSandboxRebuild(true);
$('sandboxRebuild').onclick = () => runSandboxRebuild(false);

/* ================= 系统日志（v0.31.0，PLAN 6.9） ================= */
let logPage = 1;
const LOG_LEVEL_PILL = {
  CRITICAL: 'pill st-revoked', ERROR: 'pill st-revoked',
  WARNING: 'pill st-expired', INFO: 'pill',
};
async function loadLogs(page) {
  if (typeof page === 'number') logPage = Math.max(1, page);
  const params = new URLSearchParams();
  if ($('logLevel').value) params.set('level', $('logLevel').value);
  if ($('logKeyword').value.trim()) params.set('q', $('logKeyword').value.trim());
  const since = logParamTime('logSince');
  const until = logParamTime('logUntil');
  if (since) params.set('since', String(since));
  if (until) params.set('until', String(until));
  params.set('page', String(logPage));
  params.set('size', '50');
  const { ok, status, data } = await api('/api/admin/logs?' + params.toString());
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('需要管理员角色'); return; }
  if (!ok) { toast('查询系统日志失败'); return; }
  renderLogs(data);
}
function renderLogs(d) {
  const rows = d.items || [];
  const tb = $('logRows');
  tb.innerHTML = '';
  for (const r of rows) {
    const cls = LOG_LEVEL_PILL[r.level] || 'pill';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="nowrap">${fmtMs(r.ts)}</td>` +
      `<td><span class="${cls}">${esc(r.level || '—')}</span></td>` +
      `<td class="nowrap">${esc(r.logger || '—')}</td>` +
      `<td class="nowrap"><code style="font-size:11.5px">${esc(r.request_id || '—')}</code></td>` +
      `<td class="log-msg"><div class="log-text">${esc(r.message || '')}</div></td>`;
    tb.appendChild(tr);
  }
  const total = d.total || 0;
  const size = d.size || 50;
  const pages = Math.max(1, Math.ceil(total / size));
  $('logCount').textContent = `命中 ${total} 条`;
  $('logPage').textContent = `第 ${d.page || 1} / ${pages} 页`;
  $('logPrev').disabled = (d.page || 1) <= 1;
  $('logNext').disabled = (d.page || 1) >= pages;
  $('logEmpty').style.display = rows.length ? 'none' : 'block';
  const files = d.files || [];
  $('logFiles').textContent = files.length
    ? '日志文件：' + files.map(f => `${f.name}（${Math.round(f.size / 1024)} KB）`).join('、')
    : '当前没有日志文件（LOG_FILE_ENABLED 是否开启？）';
}
$('logQuery').onclick = () => loadLogs(1);
$('logReset').onclick = () => {
  $('logLevel').value = ''; $('logKeyword').value = '';
  $('logSince').value = ''; $('logUntil').value = '';
  loadLogs(1);
};
$('logPrev').onclick = () => { if (logPage > 1) loadLogs(logPage - 1); };
$('logNext').onclick = () => loadLogs(logPage + 1);
$('logKeyword').onkeydown = e => { if (e.key === 'Enter') loadLogs(1); };

/* ================= 调度（v0.83，PLAN P17.2）：列表 + 连续失败 + 尝试明细 ================= */
const SCHED_OUTCOME_PILL = {
  completed: 'pill st-ok', failed: 'pill st-revoked', abandoned: 'pill st-revoked',
  cancelled: 'pill', skipped: 'pill st-expired', denied: 'pill st-expired',
};
let schedAttemptSchedule = '';
function schedTriggerText(r) {
  const parts = [];
  if (r.interval_seconds) parts.push(`周期 ${r.interval_seconds}s`);
  if (r.event_scope) {
    parts.push('上传事件 ' + r.event_scope + (r.name_filter ? `（${r.name_filter}）` : ''));
  }
  return parts.length ? parts.join('；') : '—';
}
async function loadSchedules() {
  const { ok, status, data } = await api('/api/admin/schedules');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('需要管理员角色'); return; }
  if (!ok) { toast('加载调度列表失败'); return; }
  renderSchedules(data);
}
function renderSchedules(d) {
  const rows = d.schedules || [];
  const tb = $('scheduleRows');
  tb.innerHTML = '';
  for (const r of rows) {
    const last = r.last_attempt;
    const lastText = last
      ? `<span class="${SCHED_OUTCOME_PILL[last.outcome] || 'pill'}">${esc(last.outcome || last.result || '—')}</span> ` +
        `<span class="muted">${esc(fmtTime(last.created_at))}</span>`
      : '<span class="muted">尚未触发</span>';
    const failPill = r.consecutive_failures > 0
      ? `<span class="pill st-revoked">${r.consecutive_failures} 次</span>`
      : '<span class="pill st-ok">0</span>';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="nowrap"><code>${esc(r.schedule_id)}</code></td>` +
      `<td>${esc(r.definition_name || '—')}</td>` +
      `<td>${esc(schedTriggerText(r))}</td>` +
      `<td>${esc(r.status || '—')}${r.running ? ' <span class="pill">运行中</span>' : ''}</td>` +
      `<td>${esc(r.creator || '—')}</td>` +
      `<td class="nowrap">${esc(r.next_run_text || '—')}</td>` +
      `<td class="nowrap">${lastText}</td>` +
      `<td>${failPill}</td>` +
      `<td><button class="btn" data-sched-attempts="${esc(r.schedule_id)}">尝试记录</button></td>`;
    tb.appendChild(tr);
  }
  $('scheduleEmpty').style.display = rows.length ? 'none' : 'block';
  $('scheduleCount').textContent = `共 ${rows.length} 个调度`;
  tb.querySelectorAll('[data-sched-attempts]').forEach(btn => {
    btn.onclick = () => loadSchedAttempts(btn.dataset.schedAttempts, true);
  });
}
async function loadSchedAttempts(scheduleId, reveal) {
  const { ok, status, data } = await api(
    '/api/admin/schedules/' + encodeURIComponent(scheduleId) + '/attempts?limit=100');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('需要管理员角色'); return; }
  if (!ok) { toast(data && data.error ? data.error : '加载触发尝试失败'); return; }
  schedAttemptSchedule = scheduleId;
  renderSchedAttempts(data);
  if (reveal) revealInView($('scheduleAttemptCard'));
}
function renderSchedAttempts(d) {
  const rows = d.attempts || [];
  const s = d.schedule || {};
  $('scheduleAttemptCard').style.display = '';
  $('scheduleAttemptTitle').textContent =
    `触发尝试 · ${s.definition_name || d.schedule_id}（${d.schedule_id}）`;
  $('scheduleAttemptMeta').textContent =
    `共 ${d.total || rows.length} 条 · 连续失败 ${d.consecutive_failures || 0} 次`;
  const tb = $('scheduleAttemptRows');
  tb.innerHTML = '';
  for (const a of rows) {
    const tr = document.createElement('tr');
    const dur = a.duration_ms ? `${a.duration_ms} ms` : '—';
    const outcome = a.outcome
      ? `<span class="${SCHED_OUTCOME_PILL[a.outcome] || 'pill'}">${esc(a.outcome)}</span>`
      : '<span class="pill">进行中</span>';
    tr.innerHTML =
      `<td class="nowrap">${esc(fmtMs(a.created_at * 1000))}</td>` +
      `<td class="nowrap"><code>${esc(a.trigger_id || '—')}</code></td>` +
      `<td>${esc(a.result || '—')}</td>` +
      `<td>${outcome}</td>` +
      `<td class="nowrap">${esc(dur)}</td>` +
      `<td class="nowrap"><code>${esc(a.run_id || '—')}</code></td>` +
      `<td class="nowrap">${esc(a.owner_id || '—')}</td>` +
      `<td>${esc(a.reason || '—')}</td>`;
    tb.appendChild(tr);
  }
}
$('scheduleRefresh').onclick = () => {
  loadSchedules();
  if (schedAttemptSchedule) loadSchedAttempts(schedAttemptSchedule);
};

/* ================= 生产自检（v0.31.0）：34 项只读检查 ================= */
const PREFLIGHT_PILL = {
  pass: 'pill st-ok', warn: 'pill st-expired',
  fail: 'pill st-revoked', skip: 'pill',
};
const PREFLIGHT_TEXT = { pass: '通过', warn: '警告', fail: '失败', skip: '跳过' };
const PREFLIGHT_GROUP = {
  模型: '模型与网关', 认证: '认证与身份', 密钥: '密钥与残留配置',
  领域包: '领域包', 沙箱: '代码沙箱', 连接器: '企业连接器',
  目录: '目录服务', 数据库: '数据库与持久化', 日志: '系统日志', 存储: '存储路径',
};
function showPreflightIdle() {
  $('preflightEmpty').style.display = 'block';
}
async function runPreflight() {
  const btn = $('preflightRun');
  btn.disabled = true;
  $('preflightCount').textContent = '运行中…';
  const { ok, status, data } = await api('/api/admin/preflight', {
    method: 'POST',
    body: JSON.stringify({ skip_network: $('preflightSkipNetwork').checked })
  });
  btn.disabled = false;
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('需要管理员角色'); return; }
  if (!ok) { $('preflightCount').textContent = ''; toast('运行自检失败'); return; }
  renderPreflight(data);
}
function renderPreflight(d) {
  const c = d.counts || {};
  const summary = $('preflightSummary');
  summary.innerHTML = ['pass', 'warn', 'fail', 'skip'].map(k =>
    `<span class="${PREFLIGHT_PILL[k]}" style="font-size:12.5px;padding:4px 12px">` +
    `${PREFLIGHT_TEXT[k]} ${esc(c[k] || 0)}</span>`).join('') +
    `<span class="pill" style="font-size:12.5px;padding:4px 12px">耗时 ${esc(d.duration_ms || 0)} ms</span>`;
  $('preflightCount').textContent = d.ok ? '结论：通过' : '结论：未通过';
  const banner = $('preflightBanner');
  if (d.ok) {
    banner.style.display = 'none';
  } else {
    banner.style.display = '';
    banner.textContent = `自检未通过：${c.fail || 0} 项失败、${c.warn || 0} 项警告，请按「修复提示」逐项处理后重跑。`;
  }
  const tb = $('preflightRows');
  tb.innerHTML = '';
  const groups = [];
  const byGroup = new Map();
  for (const item of d.checks || []) {
    if (!byGroup.has(item.group)) { byGroup.set(item.group, []); groups.push(item.group); }
    byGroup.get(item.group).push(item);
  }
  for (const g of groups) {
    const head = document.createElement('tr');
    head.className = 'group-row';
    head.innerHTML = `<td colspan="4">${esc(PREFLIGHT_GROUP[g] || g)}（${byGroup.get(g).length} 项）</td>`;
    tb.appendChild(head);
    for (const item of byGroup.get(g)) {
      const tr = document.createElement('tr');
      tr.innerHTML =
        `<td><span class="${PREFLIGHT_PILL[item.status] || 'pill'}">` +
        `${esc(PREFLIGHT_TEXT[item.status] || item.status)}</span></td>` +
        `<td><span class="uname">${esc(item.title || item.id)}</span><br>` +
        `<span class="muted" style="font-size:11.5px">${esc(item.id)}</span></td>` +
        `<td class="detail-cell" title="${esc(item.detail || '')}">${esc(item.detail || '—')}</td>` +
        `<td class="detail-cell" title="${esc(item.hint || '')}">${esc(item.hint || '—')}</td>`;
      tb.appendChild(tr);
    }
  }
  $('preflightEmpty').style.display = (d.checks || []).length ? 'none' : 'block';
}
$('preflightRun').onclick = runPreflight;
initCapacityView();

// ---- 审批面板（PLAN 3.2）：列表 + 决议（admin/approver，AC5-AC7）----
const APPROVAL_PILL = {
  pending: 'pill st-expired', approved: 'pill st-ok',
  rejected: 'pill st-revoked', expired: 'pill st-revoked', abandoned: 'pill st-revoked',
};
const APPROVAL_TEXT = {
  pending: '待审批', approved: '已批准', rejected: '已拒绝',
  expired: '已超时', abandoned: '已丢失',
};
const RESUME_PILL = {
  resuming: 'pill st-expired', done: 'pill st-ok', failed: 'pill st-revoked',
};
const RESUME_TEXT = {
  resuming: '后台执行中', done: '执行完成', failed: '执行失败',
};
async function loadApprovals() {
  const { ok, status, data } = await api('/api/approvals?limit=200');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载审批列表失败'); return; }
  renderApprovals(data.approvals || []);
}
function renderApprovals(rows) {
  const tb = $('approvalRows');
  tb.innerHTML = '';
  for (const r of rows) {
    // pending 行给批准/拒绝；已决行只读（参数摘要截断展示，title 看全文——宪法 §2）
    let ops;
    if (r.status === 'pending') {
      ops = `<button class="btn primary sm" data-approve="1" data-aid="${esc(r.aid)}">批准</button>` +
        `<button class="btn ghost sm danger-text" data-approve="0" data-aid="${esc(r.aid)}">拒绝</button>`;
    } else if (r.resume_state === 'failed') {
      ops = `<button class="btn ghost sm" data-retry="1" data-aid="${esc(r.aid)}">重试</button>`;
    } else {
      ops = '<span class="muted" style="font-size:12px">已决议</span>';
    }
    const resumeCell = r.resume_state
      ? `<span class="pill ${RESUME_PILL[r.resume_state] || ''}">${RESUME_TEXT[r.resume_state] || esc(r.resume_state)}</span>`
      : '<span class="muted">—</span>';
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td><code style="font-family:Consolas,'Courier New',monospace;font-size:12px">${esc(r.aid)}</code></td>` +
      `<td>${esc(r.tool)}</td>` +
      `<td class="detail-cell" title="${esc(r.args)}">${esc(r.args || '—')}</td>` +
      `<td><span class="pill ${APPROVAL_PILL[r.status] || ''}">${APPROVAL_TEXT[r.status] || esc(r.status)}</span></td>` +
      `<td>${resumeCell}</td>` +
      `<td>${esc(r.user_id || '—')}</td>` +
      `<td class="nowrap">${fmtTime(r.created)}</td>` +
      `<td>${esc(r.decided_by || '—')}</td>` +
      `<td class="nowrap">${fmtTime(r.decided)}</td>` +
      `<td><div class="ops">${ops}</div></td>`;
    tb.appendChild(tr);
  }
  $('approvalCount').textContent = `共 ${rows.length} 条（单次上限 200）`;
}
$('approvalRefresh').onclick = loadApprovals;
$('approvalRows').addEventListener('click', async e => {
  const btn = e.target.closest('button[data-aid]');
  if (!btn) return;
  if (btn.dataset.retry === '1') {
    if (!confirm('重试会重新执行该操作，可能重复产生副作用，仅在确认未生效时使用。确认重试？')) return;
    const { ok, status } = await api(`/api/approvals/${encodeURIComponent(btn.dataset.aid)}/retry`, { method: 'POST' });
    if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (status === 403) { toast('无决议权限'); return; }
    if (!ok) { toast('该审批单不可重试'); loadApprovals(); return; }
    toast('已重新排队，稍后由后台执行');
    loadApprovals();
    return;
  }
  const { ok, status, data } = await api('/api/approve', {
    method: 'POST',
    body: JSON.stringify({ approval_id: btn.dataset.aid, approve: btn.dataset.approve === '1' })
  });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('无决议权限'); return; }
  if (!ok) {
    toast('该审批单已被决议或不存在（可能已被其他审批人处理）');
    loadApprovals();   // 重新拉取对齐最新状态
    return;
  }
  toast(btn.dataset.approve === '1' ? '已批准，对应会话将继续执行' : '已拒绝，操作不会执行');
  loadApprovals();   // 决议后状态即时更新（AC6）
});

/* ================= 会话记录（v0.33.0）：清单 + 回放 + 删除 ================= */
const ROLE_TEXT = { user: '用户', assistant: '助手', system: '系统' };
const SESSION_PAGE_SIZE = 200;
let sessionOffset = 0;
let sessionClaimTargetId = '';

function normalizeSessionId(raw) {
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

async function loadSessions(opts) {
  if (opts && opts.reset) sessionOffset = 0;
  const isAdmin = me && me.role === 'admin';
  $('sessionClaimBox').style.display = isAdmin ? '' : 'none';
  $('sessionAnonymousWrap').style.display = isAdmin ? '' : 'none';
  const anonymousOnly = isAdmin && $('sessionAnonymousOnly').checked;
  let url = '/api/sessions?limit=200';
  if (sessionOffset > 0) url += `&offset=${sessionOffset}`;
  if (anonymousOnly) url += '&owner=anonymous';
  const { ok, status, data } = await api(url);
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载会话列表失败'); return; }
  renderSessions(data.sessions || [], anonymousOnly);
}
function renderSessions(rows, anonymousOnly) {
  const tb = $('sessionRows');
  tb.innerHTML = '';
  const isAdmin = me && me.role === 'admin';
  for (const s of rows) {
    const first = String(s.first_message || '');
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="mono">${esc(s.session_id || '—')}</td>` +
      `<td>${esc(s.user_id || '—')}</td>` +
      `<td class="num nowrap">${fmtInt(s.messages)}</td>` +
      `<td class="nowrap">${fmtTime(s.last_active)}</td>` +
      `<td class="detail-cell" title="${esc(first)}">${esc(first || '—')}</td>` +
      `<td><div class="ops">` +
        `<button class="btn sm" data-session="${esc(s.session_id)}">查看</button>` +
        (isAdmin ? `<button class="btn sm" data-session-claim="${esc(s.session_id)}">认领</button>` : '') +
        `<button class="btn sm danger-text" data-session-del="${esc(s.session_id)}">删除</button>` +
      `</div></td>`;
    tb.appendChild(tr);
  }
  $('sessionEmpty').style.display = rows.length ? 'none' : 'block';
  const scope = anonymousOnly ? '当前页未认领会话' : '当前页会话';
  $('sessionCount').textContent = `${scope} ${fmtInt(rows.length)} 个（单次上限 200）`;
  $('sessionPage').textContent = `第 ${Math.floor(sessionOffset / SESSION_PAGE_SIZE) + 1} 页`;
  $('sessionPrev').disabled = sessionOffset === 0;
  $('sessionNext').disabled = rows.length < SESSION_PAGE_SIZE;
}

async function openSessionClaim(rawId) {
  if (!me || me.role !== 'admin') { toast('仅管理员可认领会话'); return; }
  const id = normalizeSessionId(rawId);
  if (!id) { toast('请输入有效的会话 ID 或链接'); return; }
  sessionClaimTargetId = id;
  $('sessionClaimTarget').textContent =
    `会话 ${id}：认领后归属目标账号，anonymous 不再可访问。`;
  $('sessionClaimUser').value = '';
  $('sessionClaimErr').textContent = '';
  const dl = $('sessionClaimUsers');
  dl.innerHTML = '';
  const { ok, status, data } = await api('/api/admin/users');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (ok) {
    for (const u of (data.users || [])) {
      if (u.revoked) continue;
      const opt = document.createElement('option');
      opt.value = u.username;
      opt.label = u.role || '';
      dl.appendChild(opt);
    }
  }
  openModal('sessionClaimMask');
  setTimeout(() => $('sessionClaimUser').focus(), 50);
}

async function confirmSessionClaim() {
  if (!sessionClaimTargetId || !me) return;
  const rawOwner = $('sessionClaimUser').value.trim();
  const target = rawOwner || me.username;
  if (!confirm(`确认认领会话 ${sessionClaimTargetId}？\n\n目标用户：${target}`)) return;
  const btn = $('sessionClaimConfirm');
  btn.disabled = true;
  $('sessionClaimErr').textContent = '';
  try {
    const { ok, status, data } = await api(
      `/api/sessions/${encodeURIComponent(sessionClaimTargetId)}/claim`,
      { method: 'POST', body: JSON.stringify({ owner: rawOwner }) });
    if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (status === 403) { $('sessionClaimErr').textContent = '无权认领给其他用户'; return; }
    if (status === 404) {
      $('sessionClaimErr').textContent = '会话不存在，或目标用户不存在/已吊销';
      return;
    }
    if (status === 409) { $('sessionClaimErr').textContent = '该会话已归属其他账号，无法重复认领'; return; }
    if (!ok) { $('sessionClaimErr').textContent = data.error || '认领失败，请稍后重试'; return; }
    closeModal('sessionClaimMask');
    toast(`会话已认领给 ${data.owner || target}`);
    $('sessionDetail').innerHTML = '';
    loadSessions();
  } finally {
    btn.disabled = false;
  }
}
function citeText(c) {
  const doc = String(c.doc || c.kb || '来源');
  const bits = [];
  if (c.heading) bits.push(String(c.heading));
  if (c.sheet) bits.push(`工作表 ${c.sheet}`);
  if (c.a != null && c.b != null) bits.push(`第 ${c.a}–${c.b} 行`);
  else if (c.a != null) bits.push(`第 ${c.a} 行`);
  return bits.length ? `${doc} · ${bits.join(' · ')}` : doc;
}
function renderSessionDetail(sessionId, messages) {
  const box = $('sessionDetail');
  box.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'detail-head';
  const title = document.createElement('h3');
  title.textContent = `会话 ${sessionId} · ${messages.length} 条消息`;
  const close = document.createElement('button');
  close.className = 'btn sm ghost';
  close.textContent = '收起';
  close.onclick = () => { box.innerHTML = ''; };
  head.append(title, close);
  box.appendChild(head);

  const list = document.createElement('div');
  list.className = 'msg-list';
  for (const m of messages) {
    const row = document.createElement('div');
    row.className = 'msg-row';
    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    const role = String(m.role || '');
    const pill = document.createElement('span');
    pill.className = 'pill' + (role === 'assistant' ? ' st-ok' : '');
    pill.textContent = ROLE_TEXT[role] || role || '未知';
    meta.appendChild(pill);
    if (m.user_id) {
      const who = document.createElement('span');
      who.textContent = m.user_id;
      meta.appendChild(who);
    }
    const when = document.createElement('span');
    when.textContent = fmtTime(m.ts);
    meta.appendChild(when);
    row.appendChild(meta);

    const body = document.createElement('div');
    body.className = 'msg-body';
    body.textContent = String(m.content || '');
    row.appendChild(body);

    const cites = Array.isArray(m.citations) ? m.citations : [];
    if (cites.length) {
      const citeBox = document.createElement('div');
      citeBox.className = 'msg-cites';
      const label = document.createElement('div');
      label.textContent = '引用来源';
      citeBox.appendChild(label);
      for (const c of cites) {
        const item = document.createElement('span');
        item.className = 'cite-item';
        item.textContent = '· ' + citeText(c);
        citeBox.appendChild(item);
      }
      row.appendChild(citeBox);
    }
    list.appendChild(row);
  }
  if (!messages.length) {
    const empty = document.createElement('div');
    empty.className = 'audit-empty';
    empty.textContent = '该会话没有消息记录';
    list.appendChild(empty);
  }
  box.appendChild(list);
}
async function showSessionDetail(sessionId) {
  const { ok, status, data } = await api(
    `/api/sessions/${encodeURIComponent(sessionId)}/history?limit=100`);
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (status === 403) { toast('无权查看该会话'); return; }
  if (status === 404) { toast('会话不存在或已被删除'); return; }
  if (!ok) { toast('加载会话内容失败'); return; }
  renderSessionDetail(data.session_id || sessionId, data.messages || []);
  revealInView($('sessionDetail'));
}
async function deleteSession(sessionId) {
  const okConfirm = confirm(
    `确认删除会话 ${sessionId}？\n\n` +
    '该操作无法恢复：会话的全部消息、模型上下文（checkpoint）与挂起中的审批都会一并清除。');
  if (!okConfirm) return;
  const { ok, status } = await api(
    `/api/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('删除失败（无权限或会话已不存在）'); return; }
  toast('会话已删除');
  $('sessionDetail').innerHTML = '';
  loadSessions();
}
$('sessionRefresh').onclick = () => loadSessions();
$('sessionAnonymousOnly').onchange = () => loadSessions({ reset: true });
$('sessionPrev').onclick = () => {
  sessionOffset = Math.max(0, sessionOffset - SESSION_PAGE_SIZE);
  loadSessions();
};
$('sessionNext').onclick = () => {
  sessionOffset += SESSION_PAGE_SIZE;
  loadSessions();
};
$('sessionClaimBtn').onclick = () => {
  const value = $('sessionClaimId').value;
  openSessionClaim(value);
};
$('sessionClaimId').onkeydown = e => {
  if (e.key === 'Enter') { e.preventDefault(); openSessionClaim($('sessionClaimId').value); }
};
$('sessionClaimConfirm').onclick = confirmSessionClaim;
$('sessionRows').addEventListener('click', e => {
  const viewBtn = e.target.closest('button[data-session]');
  const claimBtn = e.target.closest('button[data-session-claim]');
  const delBtn = e.target.closest('button[data-session-del]');
  if (viewBtn) showSessionDetail(viewBtn.dataset.session);
  else if (claimBtn) openSessionClaim(claimBtn.dataset.sessionClaim);
  else if (delBtn) deleteSession(delBtn.dataset.sessionDel);
});

/* ================= 上传文件（v0.33.0）：清单 + 删除 ================= */
async function loadUploads() {
  const { ok, status, data } = await api('/api/uploads');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载上传文件列表失败'); return; }
  renderUploads(data.uploads || []);
}
function uploadPath(name) {
  // 服务端按 1~2 段路径校验，逐段编码并保留分隔符
  return String(name || '').split('/').map(encodeURIComponent).join('/');
}
function renderUploads(rows) {
  const tb = $('uploadRows');
  tb.innerHTML = '';
  for (const f of rows) {
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="mono">${esc(f.name || '—')}</td>` +
      `<td class="num nowrap">${fmtSize(f.size)}</td>` +
      `<td class="nowrap">${fmtTime(f.mtime)}</td>` +
      `<td><div class="ops">` +
        `<button class="btn sm danger-text" data-upload="${esc(f.name)}">删除</button>` +
      `</div></td>`;
    tb.appendChild(tr);
  }
  $('uploadEmpty').style.display = rows.length ? 'none' : 'block';
  $('uploadCount').textContent = `共 ${rows.length} 个文件`;
}
async function deleteUpload(name) {
  if (!confirm(`确认删除文件 ${name}？\n\n删除后无法恢复，需要重新上传。`)) return;
  const { ok, status } = await api('/api/uploads/' + uploadPath(name),
                                   { method: 'DELETE' });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('删除失败（无权限或文件已不存在）'); return; }
  toast('文件已删除');
  loadUploads();
}
$('uploadRefresh').onclick = loadUploads;
$('uploadRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-upload]');
  if (btn) deleteUpload(btn.dataset.upload);
});

/* ================= 产出文件（v0.34.0）：清单 + 下载（只读） ================= */
async function loadOutputs() {
  const { ok, status, data } = await api('/api/outputs');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载产出文件列表失败'); return; }
  renderOutputs(data.outputs || []);
}
function outputPath(name) {
  // 与上传文件同构：服务端按 1~2 段路径校验，逐段编码并保留分隔符
  return String(name || '').split('/').map(encodeURIComponent).join('/');
}
function renderOutputs(rows) {
  const tb = $('outputRows');
  tb.innerHTML = '';
  for (const f of rows) {
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="mono">${esc(f.name || '—')}</td>` +
      `<td class="num nowrap">${fmtSize(f.size)}</td>` +
      `<td class="nowrap">${fmtTime(f.mtime)}</td>` +
      `<td><div class="ops">` +
        `<button class="btn sm ghost" data-output="${esc(f.name)}">下载</button>` +
      `</div></td>`;
    tb.appendChild(tr);
  }
  $('outputEmpty').style.display = rows.length ? 'none' : 'block';
  $('outputCount').textContent = `共 ${rows.length} 个文件`;
}
function downloadOutput(name) {
  // 直接 <a href> 带不上 Bearer：先 fetch 拿 blob 再触发下载（与包市场同款）
  const fname = String(name || '').split('/').pop();
  fetch('/api/files/' + outputPath(name), { headers: authHdr() })
    .then(r => {
      if (r.status === 401) throw new Error('401');
      if (!r.ok) throw new Error(r.status);
      return r.blob();
    })
    .then(b => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(b);
      a.download = fname;
      a.click();
      URL.revokeObjectURL(a.href);
      toast(`已下载 ${fname}`);
    })
    .catch(err => {
      if (String(err.message) === '401') { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
      toast('下载失败（无权限或文件已移除）');
    });
}
$('outputRefresh').onclick = loadOutputs;
$('outputRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-output]');
  if (btn) downloadOutput(btn.dataset.output);
});

/* ================= 流程草稿（v0.34.0，PLAN 4.3）：清单 + 详情 + 确认/丢弃 ================= */
const DRAFT_STATUS = {
  pending: ['st-expired', '待确认'],
  confirmed: ['st-ok', '已确认'],
  discarded: ['st-revoked', '已丢弃']
};
function draftStatusPill(status) {
  const s = DRAFT_STATUS[status] || ['st-expired', status || '未知'];
  return { cls: s[0], text: s[1] };
}
async function loadDrafts() {
  const { ok, status, data } = await api('/api/orchestration-drafts');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载流程草稿列表失败'); return; }
  renderDrafts(data.drafts || []);
}
function renderDrafts(rows) {
  const tb = $('draftRows');
  tb.innerHTML = '';
  for (const d of rows) {
    const pill = draftStatusPill(d.status);
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="mono">${esc(d.draft_id || '—')}</td>` +
      `<td class="detail-cell" title="${esc(d.definition_name)}">${esc(d.definition_name || '—')}</td>` +
      `<td>${esc(d.owner || '—')}${d.owner_role ? ` <span class="muted">· ${esc(d.owner_role)}</span>` : ''}</td>` +
      `<td><span class="pill ${pill.cls}">${esc(pill.text)}</span>` +
        `${d.is_global ? ' <span class="muted">global</span>' : ''}</td>` +
      `<td class="nowrap">${fmtTime(d.created_at)}</td>` +
      `<td><div class="ops">` +
        `<button class="btn sm ghost" data-draft-view="${esc(d.draft_id)}">查看</button>` +
      `</div></td>`;
    tb.appendChild(tr);
  }
  $('draftEmpty').style.display = rows.length ? 'none' : 'block';
  $('draftCount').textContent = `共 ${rows.length} 个草稿（单次上限 200）`;
}
async function showDraftDetail(draftId) {
  const { ok, status, data } = await api(
    '/api/orchestration-drafts/' + encodeURIComponent(draftId));
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok || !data.draft) { toast('草稿不存在或无权查看'); return; }
  renderDraftDetail(data.draft);
}
function renderDraftDetail(d) {
  const box = $('draftDetail');
  box.innerHTML = '';
  const pill = draftStatusPill(d.status);

  const head = document.createElement('div');
  head.className = 'detail-head';
  const title = document.createElement('h3');
  title.textContent = `${d.definition_name || '草稿'} ${d.definition_version || ''}`.trim()
    + ` · ${pill.text}`;
  const close = document.createElement('button');
  close.className = 'btn sm ghost';
  close.textContent = '收起';
  close.onclick = () => { box.innerHTML = ''; };
  head.append(title, close);
  box.appendChild(head);

  const meta = document.createElement('div');
  meta.className = 'draft-meta';
  const bits = [
    `草稿 ${d.draft_id || '未知'}`,
    `属主 ${d.owner || '未知'}${d.owner_role ? `（${d.owner_role}）` : ''}`,
    `域 ${d.scope || '未知'}${d.is_global ? '（global，需审批）' : ''}`,
    `角色 ${d.role_count || 0} · 工具引用 ${d.tool_ref_count || 0} · 节点 ${d.step_count || 0}`,
    `创建 ${fmtTime(d.created_at)}`,
  ];
  if (d.confirmed_at) bits.push(`确认 ${fmtTime(d.confirmed_at)}${d.confirmed_by ? `（${d.confirmed_by}）` : ''}`);
  if (d.discarded_at) bits.push(`丢弃 ${fmtTime(d.discarded_at)}`);
  if (d.source_path) bits.push(`来源 ${d.source_path}`);
  meta.textContent = bits.join(' · ');
  box.appendChild(meta);

  const notes = String(d.generation_notes || '').trim();
  if (notes) {
    const n = document.createElement('div');
    n.className = 'draft-meta';
    n.textContent = `生成说明：${notes}`;
    box.appendChild(n);
  }

  const validation = d.validation || {};
  if (validation.status && validation.status !== 'ok') {
    const strip = document.createElement('div');
    strip.className = 'danger-strip';
    const errors = Array.isArray(validation.errors) ? validation.errors : [];
    strip.textContent = `校验未通过${errors.length ? `：${errors.join('；')}` : ''}`;
    box.appendChild(strip);
  }

  const matrix = Array.isArray(d.role_tools) ? d.role_tools : [];
  if (matrix.length) {
    const block = document.createElement('div');
    block.className = 'draft-block';
    const h4 = document.createElement('h4');
    h4.textContent = '角色与工具';
    const wrap = document.createElement('div');
    wrap.className = 'table-wrap';
    wrap.tabIndex = 0;
    wrap.setAttribute('aria-label', '草稿角色与工具矩阵，可横向滚动');
    const table = document.createElement('table');
    const thead = document.createElement('thead');
    const htr = document.createElement('tr');
    for (const label of ['角色 ID', '角色名', '工具']) {
      const th = document.createElement('th');
      th.textContent = label;
      htr.appendChild(th);
    }
    thead.appendChild(htr);
    const tbody = document.createElement('tbody');
    for (const r of matrix) {
      const tr = document.createElement('tr');
      const idCell = document.createElement('td');
      idCell.className = 'mono';
      idCell.textContent = String(r.id || '—');
      const nameCell = document.createElement('td');
      nameCell.textContent = String(r.name || '—');
      const toolCell = document.createElement('td');
      const tools = Array.isArray(r.tools) ? r.tools : [];
      toolCell.textContent = tools.length ? tools.join('、') : '—';
      tr.append(idCell, nameCell, toolCell);
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    wrap.appendChild(table);
    block.append(h4, wrap);
    box.appendChild(block);
  }

  if (d.yaml) {
    const block = document.createElement('div');
    block.className = 'draft-block';
    const h4 = document.createElement('h4');
    h4.textContent = '定义原文（YAML）';
    const pre = document.createElement('pre');
    pre.className = 'draft-yaml';
    pre.textContent = String(d.yaml);      // 用户可控内容一律 textContent
    block.append(h4, pre);
    box.appendChild(block);
  }

  const actions = document.createElement('div');
  actions.className = 'draft-actions';
  if (d.can_confirm) {
    const b = document.createElement('button');
    b.className = 'btn primary sm';
    b.textContent = '确认草稿';
    b.onclick = () => confirmDraft(d.draft_id, d.definition_name);
    actions.appendChild(b);
  }
  if (d.can_discard) {
    const b = document.createElement('button');
    b.className = 'btn sm danger-text';
    b.textContent = '丢弃草稿';
    b.onclick = () => discardDraft(d.draft_id, d.definition_name, d.status);
    actions.appendChild(b);
  }
  if (d.is_global) {
    const note = document.createElement('span');
    note.className = 'muted';
    note.textContent = 'global 草稿的确认与丢弃必须经审批，请在对话里继续处理。';
    actions.appendChild(note);
  } else if (!d.can_confirm && !d.can_discard) {
    const note = document.createElement('span');
    note.className = 'muted';
    note.textContent = '非本人草稿，只读。';
    actions.appendChild(note);
  }
  if (actions.children.length) box.appendChild(actions);
  revealInView(box);
}
async function confirmDraft(draftId, name) {
  if (!confirm(`确认草稿「${name || draftId}」？\n\n`
    + '确认后写入可用流程定义，可在对话里直接运行；草稿状态转为已确认。')) return;
  const { ok, status, data } = await api(
    '/api/orchestration-drafts/' + encodeURIComponent(draftId) + '/confirm',
    { method: 'POST' });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) {
    toast(data && data.message ? data.message
      : (data && data.error === 'approval_required'
         ? 'global 草稿必须经审批确认' : '确认失败（草稿可能已被处理）'));
    loadDrafts();
    return;
  }
  toast(`草稿已确认：${data.definition_name || name || draftId}`);
  await loadDrafts();
  showDraftDetail(draftId);
}
async function discardDraft(draftId, name, status) {
  const tail = status === 'pending'
    ? 'pending 草稿丢弃后文件将被删除，无法恢复。'
    : '已确认草稿丢弃只清理草稿资产，已启用的流程定义不受影响。';
  if (!confirm(`丢弃草稿「${name || draftId}」？\n\n${tail}`)) return;
  const { ok, status: code, data } = await api(
    '/api/orchestration-drafts/' + encodeURIComponent(draftId) + '/discard',
    { method: 'POST' });
  if (code === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) {
    toast(data && data.message ? data.message
      : (data && data.error === 'approval_required'
         ? 'global 草稿的丢弃必须经审批' : '丢弃失败（草稿可能已被处理）'));
    loadDrafts();
    return;
  }
  toast('草稿已丢弃');
  $('draftDetail').innerHTML = '';
  loadDrafts();
}
$('draftRefresh').onclick = () => { $('draftDetail').innerHTML = ''; loadDrafts(); };
$('draftRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-draft-view]');
  if (btn) showDraftDetail(btn.dataset.draftView);
});

/* ================= 包草稿（v0.48.0）：清单 + 预览 + 确认/放弃 ================= */
async function loadPackDrafts() {
  const { ok, status, data } = await api('/api/pack-drafts');
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载包草稿列表失败'); return; }
  renderPackDrafts(data.drafts || []);
}
function initPackUpdateForm() {
  const card = $('packUpdateCard');
  card.style.display = me && me.role === 'admin' ? '' : 'none';
  if (card.style.display === 'none' || $('packUpdateTarget').options.length) return;
  loadPackUpdateTargets();
}
async function loadPackUpdateTargets() {
  const { ok, data } = await api('/api/packs');
  if (!ok) return;
  const sel = $('packUpdateTarget');
  sel.innerHTML = '';
  for (const p of (data.packs || [])) {
    if (p.status !== 'ok') continue;
    const opt = document.createElement('option');
    opt.value = p.name;
    opt.textContent = `${p.name}（v${p.version || '?'}）`;
    sel.appendChild(opt);
  }
}
async function generatePackUpdateDraft() {
  const target_pack = $('packUpdateTarget').value;
  const doc_path = $('packUpdateDoc').value.trim();
  const requirements = $('packUpdateRequirements').value.trim();
  if (!target_pack) { toast('请选择目标包'); return; }
  if (!doc_path) { toast('请填写文档路径'); return; }
  const btn = $('packUpdateGenerate');
  btn.disabled = true;
  btn.textContent = '生成中…';
  try {
    const { ok, status, data } = await api('/api/pack-drafts/update', {
      method: 'POST',
      body: JSON.stringify({ target_pack, doc_path, requirements })
    });
    if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
    if (!ok) {
      toast((data && (data.error || data.message)) || '生成失败');
      return;
    }
    toast('已生成更新草稿');
    loadPackDrafts();
    if (data.draft_id) showPackDraftDetail(data.draft_id);
  } finally {
    btn.disabled = false;
    btn.textContent = '生成更新草稿';
  }
}
function renderPackDrafts(rows) {
  const tb = $('packDraftRows');
  tb.innerHTML = '';
  for (const d of rows) {
    const pill = packDraftStatusPill(d.status);
    const gaps = Array.isArray(d.gaps) ? d.gaps.length : 0;
    const items = packDraftGapItems(d);
    const blocking = items.filter(x => x.severity === 'blocking').length;
    const kindLabels = [...new Set(items.map(packDraftGapKindLabel))];
    const kindText = kindLabels.length
      ? ` · ${kindLabels.slice(0, 2).join('、')}`
        + (kindLabels.length > 2 ? ` 等 ${kindLabels.length} 类` : '')
      : '';
    const metrics = d.metrics || {};
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td class="mono">${esc(d.draft_id || '—')}</td>` +
      `<td class="detail-cell" title="${esc(d.description || '')}">${esc(d.name || '—')}</td>` +
      `<td>${esc(d.created_by || '—')}</td>` +
      `<td><span class="pill ${pill.cls}">${esc(pill.text)}</span></td>` +
      `<td class="nowrap">${packDraftDuration(metrics.elapsed_ms)}</td>` +
      `<td>${gaps ? `<span class="muted">${gaps} 项${kindText}`
        + `${blocking ? ` · 阻断 ${blocking}` : ''}</span>` : '—'}</td>` +
      `<td class="nowrap">${fmtTime(d.created_ts)}</td>` +
      `<td><div class="ops">` +
        `<button class="btn sm ghost" data-pack-draft-view="${esc(d.draft_id)}">查看</button>` +
      `</div></td>`;
    tb.appendChild(tr);
  }
  $('packDraftEmpty').style.display = rows.length ? 'none' : 'block';
  $('packDraftCount').textContent = `共 ${rows.length} 个包草稿`;
}
async function showPackDraftDetail(draftId) {
  const { ok, status, data } = await api(
    '/api/pack-drafts/' + encodeURIComponent(draftId));
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok || !data.draft) { toast('草稿不存在或无权查看'); return; }
  renderPackDraftDetail(data.draft);
}
function packDraftGapItems(d) {
  if (Array.isArray(d.gap_items) && d.gap_items.length) return d.gap_items;
  return (d.gaps || []).map((text, i) => ({
    id: 'legacy-' + i, text: String(text || ''), kind: 'other',
    severity: 'advisory', source: '', label: '其他'
  }));
}
function packDraftGapBadge(item) {
  const blocking = item.severity === 'blocking';
  return `<span class="gap-badge ${blocking ? 'blocking' : 'advisory'}">`
    + `${blocking ? '阻断' : '提示'}</span>`
    + `<span class="gap-type">${esc(packDraftGapKindLabel(item))}</span>`;
}
function renderPackDraftApprovalSummary(box, d) {
  if (!d.approval_summary) return;
  const summary = document.createElement('div');
  summary.className = 'approval-summary';
  const title = document.createElement('div');
  title.className = 'approval-summary-title';
  title.textContent = '审批摘要';
  const body = document.createElement('div');
  body.textContent = d.approval_summary;
  summary.append(title, body);
  box.appendChild(summary);
}
function renderPackDraftGates(box, d) {
  const gates = d.gates || {};
  if (!Object.keys(gates).length) return;
  const row = document.createElement('div');
  row.className = 'toolbar';
  row.style.margin = '8px 0';
  for (const [key, val] of Object.entries(gates)) {
    const st = (val && val.status) || 'skipped';
    const stLabel = { pass: '通过', fail: '未通过', skipped: '跳过' }[st] || st;
    const chip = document.createElement('span');
    chip.className = 'pill ' + (st === 'pass' ? 'st-ok'
      : st === 'fail' ? 'st-revoked' : 'st-expired');
    chip.textContent = `${key} ${stLabel}`;
    const issues = (val && val.issues) || [];
    chip.title = issues.length ? issues.join('\n') : `${key}：${stLabel}`;
    row.appendChild(chip);
  }
  box.appendChild(row);
}
function renderPackDraftGapList(box, d) {
  const items = packDraftGapItems(d);
  const gaps = items.map(x => x.text);
  const gapBox = document.createElement('div');
  gapBox.className = 'draft-meta';
  gapBox.textContent = gaps.length
    ? `缺口（${gaps.length}）：${gaps.join('；')}` : '缺口：无';
  box.appendChild(gapBox);
  if (!items.length) return;
  const blocking = items.filter(x => x.severity === 'blocking').length;
  const advisory = items.length - blocking;
  const counts = document.createElement('div');
  counts.className = 'draft-meta';
  counts.textContent = `阻断 ${blocking} 项 · 提示 ${advisory} 项`
    + (blocking ? ' · 阻断项处理前不能落包' : '');
  box.appendChild(counts);
  const list = document.createElement('div');
  list.className = 'gap-list';
  for (const item of items) {
    const row = document.createElement('div');
    row.className = 'gap-item';
    row.innerHTML = packDraftGapBadge(item) + `<span>${esc(item.text)}</span>`;
    list.appendChild(row);
  }
  box.appendChild(list);
}
function renderPackDraftOps(box, d) {
  const ops = document.createElement('div');
  ops.className = 'toolbar';
  ops.style.marginTop = '12px';
  if (d.can_confirm) {
    const blocked = (d.confirm_blockers || []).length > 0;
    const btn = document.createElement('button');
    btn.className = blocked ? 'btn' : 'btn primary';
    btn.textContent = blocked ? '查看阻断项' : '确认落包（代批）';
    btn.onclick = () => openPackDraftConfirmDialog(d);
    ops.appendChild(btn);
  }
  if (d.can_discard) {
    const btn = document.createElement('button');
    btn.className = 'btn';
    btn.textContent = '放弃草稿';
    btn.onclick = () => packDraftAct(d.draft_id, 'discard');
    ops.appendChild(btn);
  }
  if (!d.can_confirm && d.status === 'pending') {
    const hint = document.createElement('span');
    hint.className = 'muted';
    hint.textContent = '创建人本人在对话中确认（走审批卡片）；控制台仅审批人/管理员可为他人代批。';
    ops.appendChild(hint);
  }
  box.appendChild(ops);
}
function renderPackDraftOverview(box, d) {
  renderPackDraftApprovalSummary(box, d);
  renderPackDraftGates(box, d);
  renderPackDraftGapList(box, d);
  const spec = d.spec || {};
  const info = document.createElement('div');
  info.className = 'draft-meta';
  info.textContent = `描述：${spec.description || '（空）'}`
    + ` · 版本：${spec.version || '（空）'}`;
  box.appendChild(info);
  if (spec.prompt) {
    const prompt = document.createElement('div');
    prompt.className = 'draft-meta';
    prompt.textContent = '提示词：' + String(spec.prompt).slice(0, 240);
    box.appendChild(prompt);
  }
  if (d.can_edit) {
    const det = document.createElement('details');
    det.className = 'spec-box';
    const sum = document.createElement('summary');
    sum.textContent = '编辑基础信息（描述 / 版本 / 提示词）';
    det.appendChild(sum);
    renderPackDraftFieldEditor(det, d, ['description', 'version', 'prompt']);
    box.appendChild(det);
  }
  if (d.preview) {
    const det = document.createElement('details');
    det.className = 'spec-box';
    const sum = document.createElement('summary');
    sum.textContent = '完整预览（Markdown）';
    const pre = document.createElement('pre');
    pre.className = 'code-block';
    pre.style.whiteSpace = 'pre-wrap';
    pre.textContent = String(d.preview);
    det.append(sum, pre);
    box.appendChild(det);
  }
  renderPackDraftOps(box, d);
}
function renderPackDraftThresholdTable(box, d) {
  const models = Array.isArray((d.spec || {}).models) ? d.spec.models : [];
  if (!models.length) {
    const empty = document.createElement('div');
    empty.className = 'struct-empty';
    empty.textContent = '暂无规则模型';
    box.appendChild(empty);
    return;
  }
  const wrap = document.createElement('div');
  wrap.className = 'table-wrap';
  const rows = [];
  for (const model of models) {
    for (const t of (model.thresholds || [])) {
      rows.push(`<tr><td>${esc(model.id || '')}</td><td>${esc(t.name || '')}</td>`
        + `<td>${esc(t.value == null ? '—' : t.value)}</td>`
        + `<td class="mono">${esc(t.env || '—')}</td>`
        + `<td class="mono">${esc(t.expr || '')}</td>`
        + `<td>${esc(t.status || '')}</td>`
        + `<td class="muted">${esc(t.source_quote || '')}</td></tr>`);
    }
  }
  wrap.innerHTML = '<table><thead><tr><th>模型</th><th>参数</th><th>数值</th>'
    + '<th>环境变量</th><th>表达式</th><th>状态</th><th>原文依据</th></tr></thead>'
    + '<tbody>' + rows.join('') + '</tbody></table>';
  box.appendChild(wrap);
}
function renderPackDraftEnvTable(box, d) {
  const env = (d.spec || {}).env || {};
  const keys = Object.keys(env);
  if (!keys.length) {
    const empty = document.createElement('div');
    empty.className = 'struct-empty';
    empty.textContent = '暂无环境变量';
    box.appendChild(empty);
    return;
  }
  const wrap = document.createElement('div');
  wrap.className = 'table-wrap';
  wrap.innerHTML = '<table><thead><tr><th>键</th><th>值</th></tr></thead><tbody>'
    + keys.map(k => `<tr><td class="mono">${esc(k)}</td>`
      + `<td>${esc(env[k] == null ? '' : env[k])}</td></tr>`).join('')
    + '</tbody></table>';
  box.appendChild(wrap);
}
function renderPackDraftToolsSummary(box, d) {
  const spec = d.spec || {};
  const tools = Array.isArray(spec.tools) ? spec.tools : [];
  const skills = Array.isArray(spec.skills) ? spec.skills : [];
  const title = document.createElement('div');
  title.className = 'subhead';
  title.textContent = `工具 ${tools.length} 个 · 技能 ${skills.length} 个`;
  box.appendChild(title);
  const list = document.createElement('div');
  list.className = 'struct-list';
  for (const t of tools) {
    const row = document.createElement('div');
    row.className = 'struct-item';
    row.innerHTML = `<span class="name"><code>${esc(t.name || '')}</code>`
      + ` · ${String(t.code || '').length} 字符</span>`;
    list.appendChild(row);
  }
  for (const s of skills) {
    const row = document.createElement('div');
    row.className = 'struct-item';
    row.innerHTML = `<span class="name">技能「${esc(s.name || '')}」`
      + `${s.description ? '：' + esc(s.description) : ''}</span>`;
    list.appendChild(row);
  }
  box.appendChild(list);
}
function renderPackDraftRules(box, d) {
  renderPackDraftThresholdTable(box, d);
  if (d.can_edit) {
    renderPackDraftStructEditor(
      box, d, ['models'], '规则结构编辑（增删模型 / 阈值 / 公式）');
    renderPackDraftFieldEditor(box, d, ['models']);
  }
}
function renderPackDraftTools(box, d) {
  renderPackDraftToolsSummary(box, d);
  if (d.can_edit) {
    renderPackDraftStructEditor(
      box, d, ['tools', 'skills'], '工具与技能结构编辑');
    renderPackDraftFieldEditor(box, d, ['tools', 'skills']);
  }
}
function renderPackDraftEnv(box, d) {
  renderPackDraftEnvTable(box, d);
  if (d.can_edit) {
    renderPackDraftFieldEditor(box, d, ['env']);
    renderPackDraftStructEditor(
      box, d, ['permissions', 'requires_env', 'requires_modules'],
      '权限与依赖结构编辑');
  }
}
function renderPackDraftAdvanced(box, d) {
  if (d.preview) {
    const pre = document.createElement('pre');
    pre.className = 'code-block';
    pre.style.whiteSpace = 'pre-wrap';
    pre.textContent = String(d.preview);
    box.appendChild(pre);
  }
  if (!d.spec || !Object.keys(d.spec).length) return;
  const det = document.createElement('details');
  det.className = 'spec-box';
  det.open = true;
  const sum = document.createElement('summary');
  sum.textContent = d.can_edit ? '高级：整份规则定义（JSON，保存后复检）'
    : '高级：查看完整规则定义（JSON，只读）';
  const ta = document.createElement('textarea');
  ta.className = 'spec-editor';
  ta.spellcheck = false;
  ta.value = JSON.stringify(d.spec, null, 2);
  if (!d.can_edit) ta.readOnly = true;
  det.append(sum, ta);
  if (d.can_edit) {
    const save = document.createElement('button');
    save.className = 'btn';
    save.style.marginTop = '8px';
    save.textContent = '保存整份 JSON 并复检';
    save.onclick = () => packDraftSaveSpec(d.draft_id, ta);
    det.appendChild(save);
  }
  box.appendChild(det);
}
function renderPackDraftDetail(d) {
  const box = $('packDraftDetail');
  box.innerHTML = '';
  const pill = packDraftStatusPill(d.status);

  const head = document.createElement('div');
  head.className = 'detail-head';
  const title = document.createElement('h3');
  title.textContent = `包草稿「${d.name || '未知'}」 · ${pill.text}`;
  const close = document.createElement('button');
  close.className = 'btn sm ghost';
  close.textContent = '收起';
  close.onclick = () => { box.innerHTML = ''; };
  head.append(title, close);
  box.appendChild(head);

  const meta = document.createElement('div');
  meta.className = 'draft-meta';
  const bits = [
    `草稿 ${d.draft_id || '未知'}`,
    `创建人 ${d.created_by || '未知'}`,
    `创建 ${fmtTime(d.created_ts)}`,
  ];
  const src = d.source || {};
  if (src.path) bits.push(`来源 ${src.path}（${src.chars || 0} 字符）`);
  if (d.update_of) bits.push(`更新目标 packs/${d.update_of}`);
  if (d.confirmed_by) bits.push(`确认 ${fmtTime(d.confirmed_ts)}（${d.confirmed_by}）`);
  if (d.edited_by) bits.push(`编辑 ${fmtTime(d.edited_ts)}（${d.edited_by}）`);
  meta.textContent = bits.join(' · ');
  box.appendChild(meta);

  const metrics = d.metrics || {};
  if (metrics.calls) {
    const meter = document.createElement('div');
    meter.className = 'draft-meta';
    const parts = [
      `模型调用 ${metrics.calls} 次`,
      `总耗时 ${packDraftDuration(metrics.elapsed_ms)}`,
    ];
    if (metrics.llm_ms) parts.push(`LLM ${packDraftDuration(metrics.llm_ms)}`);
    if (metrics.total_tokens) {
      parts.push(`tokens ${packDraftTokenText(metrics.total_tokens)}`
        + `（入 ${packDraftTokenText(metrics.input_tokens)}`
        + ` / 出 ${packDraftTokenText(metrics.output_tokens)}）`);
    }
    if (metrics.model) parts.push(metrics.model);
    meter.textContent = '生成指标：' + parts.join(' · ');
    box.appendChild(meter);
  }

  const tabs = [
    ['overview', '概览', renderPackDraftOverview],
    ['rules', '规则与阈值', renderPackDraftRules],
    ['tools', '工具与技能', renderPackDraftTools],
    ['env', '环境变量', renderPackDraftEnv],
    ['advanced', '高级 JSON', renderPackDraftAdvanced],
  ];
  const nav = document.createElement('div');
  nav.className = 'draft-tabs';
  const panel = document.createElement('div');
  panel.className = 'draft-panel';
  const select = key => {
    nav.querySelectorAll('.draft-tab').forEach(x =>
      x.classList.toggle('active', x.dataset.draftTab === key));
    panel.innerHTML = '';
    const tab = tabs.find(x => x[0] === key) || tabs[0];
    tab[2](panel, d);
  };
  for (const [key, label] of tabs) {
    const tab = document.createElement('span');
    tab.className = 'draft-tab';
    tab.dataset.draftTab = key;
    tab.tabIndex = 0;
    tab.setAttribute('role', 'button');
    tab.textContent = label;
    tab.onclick = () => select(key);
    tab.onkeydown = e => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(key); }
    };
    nav.appendChild(tab);
  }
  box.append(nav, panel);
  select('overview');
  revealInView(box);
}
function openPackDraftConfirmDialog(d) {
  const items = packDraftGapItems(d);
  const blockers = d.confirm_blockers || [];
  const advisory = items.filter(x => x.severity !== 'blocking');
  const mask = document.createElement('div');
  mask.className = 'modal-mask open';
  const modal = document.createElement('div');
  modal.className = 'modal';
  modal.style.width = '560px';
  const head = document.createElement('h3');
  head.innerHTML = '<span>确认落包</span>';
  const close = document.createElement('button');
  close.className = 'close';
  close.textContent = '×';
  close.onclick = () => mask.remove();
  head.appendChild(close);
  modal.appendChild(head);
  const intro = document.createElement('div');
  intro.className = 'draft-meta';
  intro.textContent = `将把「${d.name || '未命名'}」写入 packs/，下一轮对话起生效。`
    + ` 创建人：${d.created_by || '未知'}。`;
  modal.appendChild(intro);
  if (blockers.length) {
    const block = document.createElement('div');
    block.className = 'gap-blockers';
    block.textContent = '存在阻断项，处理前不能落包：\n'
      + blockers.map(x => '· ' + x).join('\n');
    modal.appendChild(block);
  } else if (advisory.length) {
    const label = document.createElement('div');
    label.className = 'subhead';
    label.textContent = `提示级缺口（${advisory.length} 项，请逐项勾选已知悉）`;
    modal.appendChild(label);
    for (const item of advisory) {
      const choice = document.createElement('label');
      choice.className = 'gap-choice';
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.dataset.gapId = item.id;
      const text = document.createElement('span');
      text.textContent = `【${packDraftGapKindLabel(item)}】${item.text}`;
      choice.append(cb, text);
      modal.appendChild(choice);
    }
    const reasonLabel = document.createElement('div');
    reasonLabel.className = 'subhead';
    reasonLabel.textContent = '确认理由';
    modal.appendChild(reasonLabel);
    const reason = document.createElement('textarea');
    reason.placeholder = '例如：已与业务确认二线城市标准后续补充，先按现有规则落包。';
    reason.maxLength = 500;
    modal.appendChild(reason);
  } else {
    const ok = document.createElement('div');
    ok.className = 'draft-meta';
    ok.textContent = '没有需要人工确认的缺口。';
    modal.appendChild(ok);
  }
  const err = document.createElement('div');
  err.className = 'err';
  modal.appendChild(err);
  const btns = document.createElement('div');
  btns.className = 'btns';
  const cancel = document.createElement('button');
  cancel.className = 'btn';
  cancel.textContent = blockers.length ? '知道了' : '取消';
  cancel.onclick = () => mask.remove();
  btns.appendChild(cancel);
  if (!blockers.length) {
    const ok = document.createElement('button');
    ok.className = 'btn primary';
    ok.textContent = '确认落包';
    ok.onclick = async () => {
      const ack = [];
      for (const cb of modal.querySelectorAll('input[data-gap-id]')) {
        if (cb.checked) ack.push(cb.dataset.gapId);
      }
      if (advisory.length && ack.length !== advisory.length) {
        err.textContent = '请逐项勾选全部提示级缺口。';
        return;
      }
      const reasonEl = modal.querySelector('textarea');
      const reason = reasonEl ? reasonEl.value.trim() : '';
      if (advisory.length && reason.length < 2) {
        err.textContent = '请填写确认理由（至少 2 个字）。';
        return;
      }
      ok.disabled = true;
      try {
        const { ok: success, status, data } = await api(
          '/api/pack-drafts/' + encodeURIComponent(d.draft_id) + '/confirm',
          { method: 'POST',
            body: JSON.stringify({ acknowledged_gaps: ack, reason }) });
        if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
        if (!success) {
          const extra = []
            .concat(data && data.blocking ? data.blocking : [])
            .concat(data && data.unacknowledged
              ? data.unacknowledged.map(x => x.text) : []);
          err.textContent = ((data && (data.error || data.message)) || '确认失败')
            + (extra.length ? '：' + extra.join('；') : '');
          return;
        }
        toast('已落包，下一轮对话起挂载');
        mask.remove();
        $('packDraftDetail').innerHTML = '';
        loadPackDrafts();
      } finally {
        ok.disabled = false;
      }
    };
    btns.appendChild(ok);
  }
  modal.appendChild(btns);
  mask.appendChild(modal);
  document.body.appendChild(mask);
}
const PACK_FIELD_LABELS = {
  description: '描述', version: '版本', prompt: '提示词', env: '环境变量',
  models: '规则模型', tools: '工具', skills: '技能', permissions: '权限',
  requires_env: '依赖环境变量', requires_modules: '依赖模块',
  id: 'ID', purpose: '用途', thresholds: '阈值', formulas: '公式',
  name: '名称', value: '数值', expr: '表达式', op: '比较符', status: '状态',
  source_quote: '原文依据', code: '代码', instructions: '操作指令'
};
function packFieldLabel(path) {
  const labels = [];
  for (const part of String(path || '').split('/')) {
    if (/^\d+$/.test(part)) {
      if (labels.length) labels[labels.length - 1] += ` [${Number(part) + 1}]`;
    } else {
      labels.push(PACK_FIELD_LABELS[part] || part);
    }
  }
  return labels.join(' / ') || path;
}
function collectPackSpecLeaves(value, path, out) {
  if (value === null || typeof value !== 'object') {
    out.push({ path, value, kind: value === null ? 'null' : typeof value });
    return;
  }
  if (Array.isArray(value)) {
    if (!value.length || value.every(v => v === null || typeof v !== 'object')) {
      out.push({ path, value, kind: 'json' });
      return;
    }
    value.forEach((v, i) => collectPackSpecLeaves(v, path + '/' + i, out));
    return;
  }
  if (!Object.keys(value).length) {
    out.push({ path, value, kind: 'json' });
    return;
  }
  for (const [key, val] of Object.entries(value)) {
    collectPackSpecLeaves(val, path ? path + '/' + key : key, out);
  }
}
function packFieldControl(leaf, canEdit) {
  let el;
  const isLong = leaf.kind === 'string'
    && (leaf.value.length > 120 || leaf.value.includes('\n'));
  if (leaf.kind === 'boolean') {
    el = document.createElement('input');
    el.type = 'checkbox';
    el.checked = !!leaf.value;
    el.className = 'field-check';
  } else if (leaf.kind === 'json' || isLong) {
    el = document.createElement('textarea');
    el.className = 'field-input'
      + (leaf.path.endsWith('/code') || leaf.path === 'prompt' ? ' code' : '');
    el.rows = leaf.path.endsWith('/code') ? 10 : 3;
    el.value = leaf.kind === 'json'
      ? JSON.stringify(leaf.value) : String(leaf.value);
  } else {
    el = document.createElement('input');
    el.type = leaf.kind === 'number' ? 'number' : 'text';
    if (leaf.kind === 'number') el.step = 'any';
    if (leaf.kind === 'null') el.placeholder = 'null';
    el.className = 'field-input';
    el.value = leaf.value === null ? '' : String(leaf.value);
  }
  el.dataset.fieldPath = leaf.path;
  el.dataset.kind = leaf.kind;
  el.dataset.original = JSON.stringify(leaf.value);
  if (!canEdit || leaf.path === 'name') el.disabled = true;
  return el;
}
function renderPackDraftFieldEditor(box, d, groups) {
  const leaves = [];
  collectPackSpecLeaves(d.spec || {}, '', leaves);
  const byTop = {};
  for (const leaf of leaves) {
    const top = leaf.path.split('/')[0];
    (byTop[top] = byTop[top] || []).push(leaf);
  }
  const order = Array.isArray(groups) && groups.length ? groups
    : ['description', 'version', 'prompt', 'env', 'models',
       'tools', 'skills', 'permissions', 'requires_env', 'requires_modules'];
  const det = document.createElement('details');
  det.className = 'spec-box';
  det.open = true;
  const sum = document.createElement('summary');
  sum.textContent = d.can_edit
    ? '字段编辑（推荐，保存后自动复检）' : '字段内容（只读）';
  const wrap = document.createElement('div');
  wrap.className = 'field-editor';
  for (const top of order) {
    const rows = byTop[top];
    if (!rows || !rows.length) continue;
    const sec = document.createElement('details');
    sec.className = 'field-section';
    sec.open = ['description', 'version', 'prompt', 'env'].includes(top);
    const secSum = document.createElement('summary');
    secSum.textContent = `${PACK_FIELD_LABELS[top] || top}（${rows.length} 项）`;
    const grid = document.createElement('div');
    grid.className = 'field-grid';
    for (const leaf of rows) {
      const row = document.createElement('div');
      row.className = 'field-row';
      const label = document.createElement('label');
      label.textContent = packFieldLabel(leaf.path);
      row.append(label, packFieldControl(leaf, d.can_edit));
      grid.appendChild(row);
    }
    sec.append(secSum, grid);
    wrap.appendChild(sec);
  }
  if (d.can_edit) {
    const save = document.createElement('button');
    save.className = 'btn primary';
    save.style.marginTop = '8px';
    save.textContent = '保存字段修改并复检';
    save.onclick = () => packDraftSaveFields(d.draft_id, wrap);
    wrap.appendChild(save);
  }
  det.append(sum, wrap);
  box.appendChild(det);
}
function packDraftStructButton(parent, text, handler, cls) {
  const btn = document.createElement('button');
  btn.className = cls || 'btn';
  btn.textContent = text;
  btn.onclick = handler;
  parent.appendChild(btn);
  return btn;
}
async function packDraftStructApply(draftId, op, path, value) {
  const edit = { op, path };
  if (op !== 'remove') edit.value = value;
  const { ok, status, data } = await api(
    '/api/pack-drafts/' + encodeURIComponent(draftId) + '/fields',
    { method: 'POST', body: JSON.stringify({ edits: [edit] }) });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) {
    toast((data && (data.error || data.message)) || '结构调整失败');
    return;
  }
  toast((data.message || '已保存').split('\n')[0]);
  showPackDraftDetail(draftId);
  loadPackDrafts();
}
function packDraftRemoveItem(draftId, path, label) {
  if (!confirm(`确定删除「${label}」？`)) return;
  packDraftStructApply(draftId, 'remove', path);
}
function packDraftStructRow(container, text, onRemove) {
  const row = document.createElement('div');
  row.className = 'struct-item';
  const name = document.createElement('span');
  name.className = 'name';
  name.textContent = text;
  row.appendChild(name);
  const del = document.createElement('button');
  del.className = 'btn danger';
  del.textContent = '删除';
  del.onclick = onRemove;
  row.appendChild(del);
  container.appendChild(row);
  return row;
}
function packDraftModelNested(box, d, model, modelIndex) {
  for (const key of ['thresholds', 'formulas']) {
    const items = Array.isArray(model[key]) ? model[key] : [];
    const sub = document.createElement('div');
    sub.className = 'struct-sub';
    const title = document.createElement('div');
    title.className = 'struct-empty';
    title.textContent = `${PACK_FIELD_LABELS[key]}（${items.length}）`;
    sub.appendChild(title);
    items.forEach((item, index) => {
      packDraftStructRow(
        sub, `#${index + 1} ${item.name || key}`,
        () => packDraftRemoveItem(
          d.draft_id, `models/${modelIndex}/${key}/${index}`,
          item.name || key));
    });
    const actions = document.createElement('div');
    actions.className = 'struct-actions';
    packDraftStructButton(
      actions, key === 'thresholds' ? '添加阈值' : '添加公式',
      () => {
        const n = items.length + 1;
        const fallback = `${key === 'thresholds' ? 'threshold' : 'formula'}_${n}`;
        const name = prompt(
          `${key === 'thresholds' ? '阈值' : '公式'}名称`, fallback);
        if (!name) return;
        const value = key === 'thresholds'
          ? { name, env: null, expr: 'x > 0', op: '>', status: 'missing',
              source_quote: '' }
          : { name, expr: 'x > 0', status: 'missing', source_quote: '' };
        packDraftStructApply(
          d.draft_id, 'add', `models/${modelIndex}/${key}`, value);
      });
    sub.appendChild(actions);
    box.appendChild(sub);
  }
}
function renderPackDraftStructEditor(box, d, sections, title) {
  if (!d.can_edit) return;
  const spec = d.spec || {};
  const allSections = ['models', 'tools', 'skills',
    'permissions', 'requires_env', 'requires_modules'];
  const chosen = Array.isArray(sections) && sections.length
    ? sections.filter(x => allSections.includes(x)) : allSections;
  const det = document.createElement('details');
  det.className = 'spec-box';
  det.open = true;
  const sum = document.createElement('summary');
  sum.textContent = title || '结构编辑（增删模型 / 阈值 / 公式 / 工具 / 技能）';
  const wrap = document.createElement('div');
  wrap.className = 'field-editor';

  const actions = document.createElement('div');
  actions.className = 'struct-actions';
  if (chosen.includes('models')) {
    packDraftStructButton(actions, '添加模型', () => {
      const fallback = `model-${(spec.models || []).length + 1}`;
      const id = prompt('模型 ID（小写字母、数字、连字符）', fallback);
      if (!id) return;
      packDraftStructApply(d.draft_id, 'add', 'models',
        { id, purpose: '', thresholds: [], formulas: [] });
    });
  }
  if (chosen.includes('tools')) {
    packDraftStructButton(actions, '添加工具', () => {
      const fallback = `tool_${(spec.tools || []).length + 1}`;
      const name = prompt('工具名（小写字母、数字、下划线）', fallback);
      if (!name) return;
      const code = `def ${name}(value=0.0) -> str:\n`
        + `    """新增工具，请补充说明并替换实现。"""\n`
        + `    return str(value)\n`;
      packDraftStructApply(d.draft_id, 'add', 'tools', { name, code });
    });
  }
  if (chosen.includes('skills')) {
    packDraftStructButton(actions, '添加技能', () => {
      const fallback = `skill-${(spec.skills || []).length + 1}`;
      const name = prompt('技能名（小写字母、数字、连字符）', fallback);
      if (!name) return;
      packDraftStructApply(d.draft_id, 'add', 'skills',
        { name, description: '', instructions: '' });
    });
  }
  wrap.appendChild(actions);

  if (chosen.includes('models')) {
    const models = Array.isArray(spec.models) ? spec.models : [];
    const modelBox = document.createElement('div');
    modelBox.className = 'struct-list';
    if (!models.length) {
      const empty = document.createElement('div');
      empty.className = 'struct-empty';
      empty.textContent = '暂无规则模型';
      modelBox.appendChild(empty);
    }
    models.forEach((model, index) => {
      const row = packDraftStructRow(
        modelBox, `模型 #${index + 1}：${model.id || '（无 ID）'}`,
        () => packDraftRemoveItem(
          d.draft_id, `models/${index}`, model.id || `模型 #${index + 1}`));
      const nested = document.createElement('div');
      nested.style.width = '100%';
      packDraftModelNested(nested, d, model, index);
      row.style.flexWrap = 'wrap';
      row.appendChild(nested);
    });
    wrap.appendChild(modelBox);
  }

  for (const key of ['tools', 'skills']) {
    if (!chosen.includes(key)) continue;
    const items = Array.isArray(spec[key]) ? spec[key] : [];
    const heading = document.createElement('div');
    heading.className = 'struct-empty';
    heading.style.marginTop = '8px';
    heading.textContent = `${PACK_FIELD_LABELS[key]}（${items.length}）`;
    wrap.appendChild(heading);
    const list = document.createElement('div');
    list.className = 'struct-list';
    items.forEach((item, index) => {
      packDraftStructRow(
        list, `#${index + 1} ${item.name || '（无名称）'}`,
        () => packDraftRemoveItem(
          d.draft_id, `${key}/${index}`, item.name || key));
    });
    wrap.appendChild(list);
  }

  for (const key of ['permissions', 'requires_env', 'requires_modules']) {
    if (!chosen.includes(key)) continue;
    const items = Array.isArray(spec[key]) ? spec[key] : [];
    const heading = document.createElement('div');
    heading.className = 'struct-empty';
    heading.style.marginTop = '8px';
    heading.textContent = `${PACK_FIELD_LABELS[key]}（${items.length}）`;
    wrap.appendChild(heading);
    const list = document.createElement('div');
    list.className = 'struct-list';
    items.forEach((item, index) => {
      packDraftStructRow(
        list, String(item),
        () => packDraftRemoveItem(d.draft_id, `${key}/${index}`, String(item)));
    });
    const scalarActions = document.createElement('div');
    scalarActions.className = 'struct-actions';
    packDraftStructButton(
      scalarActions, `添加${PACK_FIELD_LABELS[key]}`, () => {
        const value = prompt(`请输入${PACK_FIELD_LABELS[key]}`, '');
        if (!value) return;
        packDraftStructApply(d.draft_id, 'add', key, value);
      });
    wrap.appendChild(scalarActions);
  }

  det.append(sum, wrap);
  box.appendChild(det);
}
async function packDraftSaveFields(draftId, container) {
  const edits = [];
  for (const el of container.querySelectorAll('[data-field-path]')) {
    if (el.disabled) continue;
    const kind = el.dataset.kind;
    let value;
    if (kind === 'boolean') {
      value = el.checked;
    } else if (kind === 'number') {
      if (!el.value.trim()) value = null;
      else {
        value = Number(el.value);
        if (!Number.isFinite(value)) { toast('数字字段格式不正确'); return; }
      }
    } else if (kind === 'null') {
      value = el.value.trim() ? el.value : null;
    } else if (kind === 'json') {
      try { value = JSON.parse(el.value); }
      catch (e) { toast('列表字段格式不正确：' + e.message); return; }
    } else {
      value = el.value;
    }
    const original = JSON.parse(el.dataset.original);
    if (JSON.stringify(original) !== JSON.stringify(value)) {
      edits.push({ path: el.dataset.fieldPath, value });
    }
  }
  if (!edits.length) { toast('没有字段变化'); return; }
  const { ok, status, data } = await api(
    '/api/pack-drafts/' + encodeURIComponent(draftId) + '/fields',
    { method: 'POST', body: JSON.stringify({ edits }) });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) {
    toast((data && (data.error || data.message)) || '保存字段失败');
    return;
  }
  toast((data.message || '已保存').split('\n')[0]);
  showPackDraftDetail(draftId);
  loadPackDrafts();
}
async function packDraftSaveSpec(draftId, ta) {
  let spec;
  try { spec = JSON.parse(ta.value); }
  catch (e) { toast('JSON 解析失败：' + e.message); return; }
  if (!confirm('保存会覆盖当前草稿 spec，并重新执行 G1/G3/G4/G5。继续？')) return;
  const { ok, status, data } = await api(
    '/api/pack-drafts/' + encodeURIComponent(draftId) + '/edit',
    { method: 'POST', body: JSON.stringify({ spec }) });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) {
    toast((data && (data.error || data.message)) || '保存失败');
    return;
  }
  toast((data.message || '已保存').split('\n')[0]);
  showPackDraftDetail(draftId);
  loadPackDrafts();
}
async function packDraftAct(draftId, action) {
  const verb = action === 'confirm' ? '确认落包' : '放弃';
  if (!confirm(`确定${verb}草稿 ${draftId}？`)) return;
  const { ok, status, data } = await api(
    '/api/pack-drafts/' + encodeURIComponent(draftId) + '/' + action,
    { method: 'POST' });
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) {
    toast((data && (data.error || data.message)) || `${verb}失败`);
    return;
  }
  toast(action === 'confirm' ? '已落包，下一轮对话起挂载' : '草稿已放弃');
  $('packDraftDetail').innerHTML = '';
  loadPackDrafts();
}
$('packDraftRefresh').onclick = () => { $('packDraftDetail').innerHTML = ''; loadPackDrafts(); };
$('packUpdateGenerate').onclick = generatePackUpdateDraft;
$('packDraftRows').addEventListener('click', e => {
  const btn = e.target.closest('button[data-pack-draft-view]');
  if (btn) showPackDraftDetail(btn.dataset.packDraftView);
});

/* ================= 记忆管理（v0.20.0，PLAN 8.1） ================= */
async function loadMemories() {
  const enabled = $('memFilterEnabled').value;
  const category = $('memFilterCategory').value;
  let url = '/api/memories?';
  if (enabled) url += `enabled=${enabled}&`;
  if (category) url += `category=${category}&`;
  const { ok, status, data } = await api(url.replace(/&$/, ''));
  if (status === 401) { auth.apiKey = ''; showLogin('凭据无效，请重新登录'); return; }
  if (!ok) { toast('加载记忆列表失败'); return; }
  renderMemories(data || []);
}
function renderMemories(rows) {
  const tb = $('memoryRows');
  tb.innerHTML = '';
  for (const r of rows) {
    const statusPill = r.enabled
      ? '<span class="pill ok">启用</span>'
      : '<span class="pill">禁用</span>';
    const ops = `<button class="btn sm" data-mem-edit="${r.id}">编辑</button>` +
                `<button class="btn sm danger-text" data-mem-del="${r.id}">删除</button>`;
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td>${r.id}</td>` +
      `<td>${esc(r.user_id)}</td>` +
      `<td>${esc(r.category)}</td>` +
      `<td class="detail-cell" title="${esc(r.content)}">${esc(r.content.substring(0, 50))}${r.content.length > 50 ? '…' : ''}</td>` +
      `<td class="nowrap">${fmtTime(r.updated)}</td>` +
      `<td>${statusPill}</td>` +
      `<td><div class="ops">${ops}</div></td>`;
    tb.appendChild(tr);
  }
  renderMergeHints(rows);
}
async function renderMergeHints(rows) {
  // PLAN 8.5：合并建议改走服务端两级判重（关键词预过滤 → LLM 裁决），
  // 仅展示 LLM 拿不准（uncertain）的对；确定重复的已在写入时自动合并。
  let pairs = [];
  try {
    const resp = await api('/api/memories/similar');
    if (resp.ok && Array.isArray(resp.data)) pairs = resp.data;
  } catch (e) { console.warn('合并建议加载失败', e); }
  const box = $('mergeHints');
  if (!pairs.length) { box.innerHTML = ''; return; }
  box.innerHTML = '<h3>💡 合并建议（' + pairs.length + ' 对）</h3>' +
    pairs.map(p =>
      `<div style="padding:8px;margin:6px 0;border:1px solid #d0d7de;border-radius:4px;background:#f6f8fa;">` +
      `<strong>建议合并：</strong>${esc(p.keep.content.substring(0, 40))}… ` +
      `<span style="color:#57606a;">（替换 ${esc(p.drop.content.substring(0, 40))}…）</span>` +
      `<button class="btn sm primary" style="margin-left:8px;" ` +
      `onclick="mergeMemory(${p.keep.id}, [${p.drop.id}])">合并</button>` +
      `</div>`
    ).join('');
}
async function mergeMemory(keepId, dropIds) {
  if (!confirm(`确认合并？保留记忆 ${keepId}，删除 ${dropIds.length} 条。`)) return;
  const { ok } = await api('/api/memories/merge', {
    method: 'POST',
    body: JSON.stringify({ keep_id: keepId, merge_from_ids: dropIds })
  });
  if (ok) { toast('已合并'); loadMemories(); }
  else toast('合并失败');
}
function showMemoryCreate() {
  const content = prompt('输入记忆内容（如「我喜欢中文回复」）：');
  if (!content) return;
  const category = prompt('输入类别（preference/fact/project/context，默认 fact）：') || 'fact';
  api('/api/memories', {
    method: 'POST',
    body: JSON.stringify({ content, category })
  }).then(({ ok }) => {
    if (ok) { toast('已创建'); loadMemories(); }
    else toast('创建失败');
  });
}
$('memoryRows').addEventListener('click', async e => {
  const editBtn = e.target.closest('button[data-mem-edit]');
  const delBtn = e.target.closest('button[data-mem-del]');
  if (editBtn) {
    const id = editBtn.dataset.memEdit;
    const newContent = prompt('编辑记忆内容：');
    if (newContent) {
      const { ok } = await api(`/api/memories/${id}`, {
        method: 'PATCH',
        body: JSON.stringify({ content: newContent })
      });
      if (ok) { toast('已更新'); loadMemories(); }
      else toast('更新失败');
    }
  } else if (delBtn) {
    if (!confirm('确认删除该记忆？')) return;
    const id = delBtn.dataset.memDel;
    const { ok } = await api(`/api/memories/${id}`, { method: 'DELETE' });
    if (ok) { toast('已删除'); loadMemories(); }
    else toast('删除失败');
  }
});

checkHealth();
setInterval(checkHealth, 5000);

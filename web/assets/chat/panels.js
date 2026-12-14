// 记录面板开关与空态辅助（v0.68）
export function setPanelOpen(panel, open, renderPanel) {
  panel.classList.toggle('open', open);
  document.getElementById('panelBtn').setAttribute('aria-expanded', String(open));
  if (open) renderPanel();
}
export function panelEmpty(host, text) {
  const div = document.createElement('div');
  div.className = 'panel-empty';
  div.textContent = text;
  host.appendChild(div);
}

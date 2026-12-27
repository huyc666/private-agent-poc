// 对话内受约束生成式卡片渲染（PLAN 20.1 / v0.95）
// 安全口径：只用 createElement / textContent，不拼 HTML；ECharts tooltip 用 richText。

const CARD_TYPES = new Set(['stat_group', 'table', 'bar_chart', 'form']);
const FIELD_TYPES = new Set(['text', 'number', 'select', 'textarea']);
const BAR_COLOR = '#3b6ef6';
const chartInstances = [];

export function validateClientCard(card) {
  try {
    if (!card || typeof card !== 'object' || Array.isArray(card)) return false;
    if (!CARD_TYPES.has(card.type)) return false;
    if (typeof card.title !== 'string') return false;
    if (card.type === 'stat_group' || card.type === 'bar_chart') return Array.isArray(card.items);
    if (card.type === 'table') return Array.isArray(card.columns) && Array.isArray(card.rows);
    if (card.type === 'form') {
      return Array.isArray(card.fields)
        && card.fields.every(f => f && typeof f === 'object' && typeof f.label === 'string'
          && typeof f.name === 'string' && FIELD_TYPES.has(f.type));
    }
    return false;
  } catch (_) {
    return false;
  }
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function cellText(v) {
  if (v === null || v === undefined) return '';
  return String(v);
}

function sortValueComparable(a, b) {
  const num = v => {
    if (typeof v === 'boolean' || v === null || v === undefined) return null;
    if (typeof v === 'string' && v.trim() === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  };
  const na = num(a);
  const nb = num(b);
  if (na !== null && nb !== null) return na - nb;
  return String(a ?? '').localeCompare(String(b ?? ''), 'zh-CN');
}

function renderStatGroup(root, card) {
  const grid = el('div', 'ui-stat-grid');
  for (const it of card.items) {
    if (!it || typeof it !== 'object') continue;
    const box = el('div', 'ui-stat');
    box.appendChild(el('div', 'ui-stat-label', it.label ?? ''));
    const unit = it.unit ? ` ${it.unit}` : '';
    box.appendChild(el('div', 'ui-stat-value', `${cellText(it.value)}${unit}`));
    if (it.delta) box.appendChild(el('div', 'ui-stat-delta', it.delta));
    grid.appendChild(box);
  }
  root.appendChild(grid);
}

function renderTable(root, card) {
  const wrap = el('div', 'ui-table-wrap');
  const table = el('table', 'ui-table');
  const thead = el('thead');
  const headTr = el('tr');
  const tbody = el('tbody');
  const cols = card.columns.slice();
  let sortState = null; // {colIdx, dir: 'asc'|'desc'}
  const sortable = card.sortable !== false;

  const drawBody = rows => {
    tbody.textContent = '';
    for (const row of rows) {
      const tr = el('tr');
      for (const cell of (Array.isArray(row) ? row : [])) tr.appendChild(el('td', '', cellText(cell)));
      tbody.appendChild(tr);
    }
  };

  cols.forEach((col, idx) => {
    const th = el('th');
    th.setAttribute('aria-sort', 'none');
    if (sortable) {
      const btn = el('button', 'ui-th-btn', col);
      btn.setAttribute('type', 'button');
      btn.addEventListener('click', () => {
        if (sortState && sortState.colIdx === idx) {
          sortState = sortState.dir === 'asc' ? { colIdx: idx, dir: 'desc' } : null;
        } else {
          sortState = { colIdx: idx, dir: 'asc' };
        }
        for (const otherTh of thead.children) otherTh.setAttribute('aria-sort', 'none');
        const indexed = card.rows.map((r, i) => ({ r, i }));
        if (sortState) {
          const mul = sortState.dir === 'asc' ? 1 : -1;
          indexed.sort((a, b) => {
            const cmp = sortValueComparable(a.r[idx], b.r[idx]);
            return cmp !== 0 ? mul * cmp : a.i - b.i;
          });
          th.setAttribute('aria-sort', sortState.dir === 'asc' ? 'ascending' : 'descending');
        }
        drawBody(indexed.map(x => x.r));
      });
      th.appendChild(btn);
    } else {
      th.textContent = String(col);
    }
    headTr.appendChild(th);
  });
  thead.appendChild(headTr);
  drawBody(card.rows);
  table.appendChild(thead);
  table.appendChild(tbody);
  wrap.appendChild(table);
  root.appendChild(wrap);
}

function renderBarChart(root, card) {
  const labels = [];
  const values = [];
  for (const it of card.items) {
    if (!it || typeof it !== 'object') continue;
    labels.push(String(it.label ?? ''));
    values.push(Number(it.value) || 0);
  }
  const chartEl = el('div', 'ui-chart');
  chartEl.style.height = '240px';
  chartEl.style.width = '100%';
  const ec = (typeof window !== 'undefined' && window.echarts) ? window.echarts : null;
  if (ec && typeof ec.init === 'function') {
    root.appendChild(chartEl);
    const inst = ec.init(chartEl);
    inst.setOption({
      tooltip: { trigger: 'axis', renderMode: 'richText', confine: true },
      grid: { left: 12, right: 20, top: 32, bottom: 32, containLabel: true },
      xAxis: { type: 'category', data: labels, axisLabel: { interval: 0, rotate: labels.some(l => l.length > 4) ? 24 : 0, overflow: 'truncate', width: 90 } },
      yAxis: { type: 'value', axisLabel: { inside: false } },
      series: [{ type: 'bar', barMaxWidth: 48, data: values, name: card.title, itemStyle: { color: BAR_COLOR } }],
    });
    const doResize = () => { try { inst.resize(); } catch (_) {} };
    doResize();
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(doResize);
      ro.observe(root);
    } else if (typeof window !== 'undefined' && window.addEventListener) {
      window.addEventListener('resize', doResize);
    }
    chartInstances.push(inst);
    return;
  }
  const fb = el('div', 'ui-chart-fallback');
  card.items.forEach(it => {
    if (!it) return;
    const unit = card.unit ? ` ${card.unit}` : '';
    fb.appendChild(el('div', 'ui-chart-fallback-row', `${it.label ?? ''}：${it.value}${unit}`));
  });
  root.appendChild(fb);
}

function renderForm(root, card, onFormSubmit) {
  const form = el('form', 'ui-form');
  const controls = [];
  for (const f of card.fields) {
    if (!f || typeof f !== 'object') continue;
    const wrap = el('div', 'ui-field');
    const label = el('label', 'ui-field-label', f.required ? `${f.label} *` : f.label);
    let control;
    if (f.type === 'textarea') control = el('textarea', 'ui-input');
    else if (f.type === 'select') {
      control = el('select', 'ui-input');
      for (const opt of (Array.isArray(f.options) ? f.options : [])) {
        control.appendChild(el('option', '', opt));
      }
    } else control = el('input', 'ui-input');
    if (f.type === 'text' || f.type === 'number') {
      control.setAttribute('type', f.type);
      control.type = f.type;
    }
    if (f.placeholder) control.setAttribute('placeholder', f.placeholder);
    const initial = f.default !== undefined && f.default !== null && f.default !== ''
      ? String(f.default) : '';
    control.value = initial;
    wrap.appendChild(label);
    wrap.appendChild(control);
    form.appendChild(wrap);
    controls.push({ spec: f, control });
  }
  const btn = el('button', 'ui-form-submit', card.submit_label || '发送');
  btn.setAttribute('type', 'submit');
  form.appendChild(btn);
  form.addEventListener('submit', ev => {
    if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
    let valid = true;
    for (const { spec, control } of controls) {
      if (spec.required && !String(control.value || '').trim()) {
        control.classList.add('ui-invalid');
        valid = false;
      } else {
        control.classList.remove('ui-invalid');
      }
    }
    if (!valid) return;
    const lines = [`「${card.title}」提交：`];
    for (const { spec, control } of controls) {
      lines.push(`- ${spec.label}：${String(control.value || '').trim()}`);
    }
    const ok = typeof onFormSubmit === 'function' ? onFormSubmit(lines.join('\n')) : false;
    if (ok !== false) {
      btn.disabled = true;
      btn.textContent = '已提交';
    }
  });
  root.appendChild(form);
}

export function renderUiCards(container, cards, onFormSubmit) {
  const created = [];
  if (!container || !Array.isArray(cards)) return created;
  for (const card of cards) {
    if (!validateClientCard(card)) continue;
    const root = el('div', `ui-card ui-card-${card.type}`);
    root.dataset.cardType = card.type;
    root.appendChild(el('div', 'ui-card-title', card.title));
    if (card.note) root.appendChild(el('div', 'ui-card-note', card.note));
    if (card.type === 'stat_group') renderStatGroup(root, card);
    else if (card.type === 'table') renderTable(root, card);
    else if (card.type === 'bar_chart') renderBarChart(root, card);
    else if (card.type === 'form') renderForm(root, card, onFormSubmit);
    container.appendChild(root);
    container.classList.add('has-ui-cards');
    if (card.type === 'bar_chart' && typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => {
        for (const inst of chartInstances) {
          try { inst.resize(); } catch (_) {}
        }
      });
    }
    created.push(root);
  }
  return created;
}

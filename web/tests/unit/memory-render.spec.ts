import { describe, expect, it } from "vitest";
import { createSSRApp } from "vue";
import { renderToString } from "vue/server-renderer";
import MemoryView from "../../ui/memory/MemoryView.vue";
import { createMemoryStore } from "../../ui/memory/state.js";
import type { MemoryHost, MemoryRow, MergePair } from "../../ui/memory/types.js";

function makeStore(rows: MemoryRow[], pairs: MergePair[] = []) {
  const host: MemoryHost = {
    api: async <T,>() => ({ ok: true, status: 200, data: null as T | null }),
    toast: () => {},
    onUnauthorized: () => {},
  };
  const store = createMemoryStore(host);
  store.rows = rows;
  store.mergePairs = pairs;
  return store;
}

async function render(store: ReturnType<typeof createMemoryStore>): Promise<string> {
  const app = createSSRApp(MemoryView, { store });
  return renderToString(app);
}

function localDateTime(seconds: number): string {
  const date = new Date(seconds * 1000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

const LONG = "长".repeat(60);

function baseRows(): MemoryRow[] {
  return [
    {
      id: 5,
      user_id: "alice",
      content: "短内容",
      category: "preference",
      updated: 1767225600,
      enabled: true,
    },
    {
      id: 6,
      user_id: "bob",
      content: LONG,
      category: "fact",
      updated: 0,
      enabled: false,
    },
  ];
}

describe("memory slice render shell", () => {
  it("renders legacy filters, table headers and footnote without inline handlers", async () => {
    const html = await render(makeStore([]));
    expect(html).toContain('id="memFilterEnabled"');
    expect(html).toContain('id="memFilterCategory"');
    expect(html).toMatch(/<option value=""[^>]*>全部<\/option>/);
    expect(html).toMatch(/<option value="1"[^>]*>启用<\/option>/);
    expect(html).toMatch(/<option value="0"[^>]*>禁用<\/option>/);
    for (const [value, label] of [
      ["preference", "偏好"],
      ["fact", "事实"],
      ["project", "项目"],
      ["context", "上下文"],
    ]) {
      expect(html).toMatch(new RegExp(`<option value="${value}"[^>]*>${label}</option>`));
    }
    expect(html).toMatch(/<button[^>]*>查询<\/button>/);
    expect(html).toMatch(/<button[^>]*>新建记忆<\/button>/);
    for (const header of ["ID", "用户", "类别", "内容", "更新时间", "状态", "操作"]) {
      expect(html).toContain(`<th>${header}</th>`);
    }
    expect(html).toContain(
      "记忆按用户隔离：普通用户仅见本人；管理员见全量。对话中可说「记住…」显式写入。");
    expect(html).toMatch(/<tbody id="memoryRows">(?:\s|<!--.*?-->)*<\/tbody>/);
    expect(html).toContain('id="mergeHints"');
    expect(html).not.toContain("onclick=");
    expect(html).not.toContain("合并建议");
  });

  it("renders the table container as a focusable horizontal scroller", async () => {
    const html = await render(makeStore(baseRows()));
    expect(html).toMatch(/class="table-wrap"[^>]*tabindex="0"/);
    expect(html).toContain('aria-label="记忆列表，可横向滚动"');
  });
});

describe("memory slice table rows", () => {
  it("renders legacy columns, status pills, ops buttons and truncated content", async () => {
    const rows = baseRows();
    const html = await render(makeStore(rows));
    expect(html).toContain("<td>5</td>");
    expect(html).toContain("<td>alice</td>");
    expect(html).toContain("<td>preference</td>");
    expect(html).toContain(
      `<td class="detail-cell" title="短内容">短内容</td>`);
    expect(html).toContain(">短内容</td>");
    expect(html).toContain(`title="${LONG}"`);
    expect(html).toContain(`>${"长".repeat(50)}…</td>`);
    expect(html).toContain(
      `<td class="nowrap">${localDateTime(1767225600)}</td>`);
    expect(html).toContain('<span class="pill ok">启用</span>');
    expect(html).toContain('<span class="pill">禁用</span>');
    expect(html).toContain('data-mem-edit="5"');
    expect(html).toContain('data-mem-del="5"');
    expect(html).toContain('class="btn sm"');
    expect(html).toContain('class="btn sm danger-text"');
    expect(html).toMatch(
      new RegExp(`<td class="nowrap">—</td>`));
  });

  it("escapes user content and user ids without v-html", async () => {
    const rows: MemoryRow[] = [{
      id: 8,
      user_id: "<b>evil</b>",
      content: '<img src=x onerror="alert(1)">',
      category: "fact",
      updated: 0,
      enabled: true,
    }];
    const html = await render(makeStore(rows));
    expect(html).not.toContain("<img src=x");
    expect(html).not.toContain("<b>evil</b>");
    expect(html).toContain("&lt;img src=x onerror=");
    expect(html).toContain("&lt;b&gt;evil&lt;/b&gt;");
  });

  it("keeps exactly 50 characters unellipsized", async () => {
    const content = "五".repeat(50);
    const rows: MemoryRow[] = [{
      id: 9,
      user_id: "u",
      content,
      category: "fact",
      updated: 0,
      enabled: true,
    }];
    const html = await render(makeStore(rows));
    expect(html).toContain(`>${content}</td>`);
    expect(html).not.toContain(`>${content}…</td>`);
  });
});

describe("memory slice merge hints", () => {
  it("renders pair count, 40-char summaries and merge buttons without inline handlers", async () => {
    const rows: MemoryRow[] = [
      {
        id: 1,
        user_id: "u",
        content: "甲".repeat(45),
        category: "fact",
        updated: 0,
        enabled: true,
      },
      {
        id: 2,
        user_id: "u",
        content: "乙".repeat(45),
        category: "fact",
        updated: 0,
        enabled: true,
      },
    ];
    const html = await render(makeStore(rows, [{ keep: rows[0], drop: rows[1] }]));
    const hints = html.slice(html.indexOf('id="mergeHints"'));
    expect(hints).toContain("💡 合并建议（1 对）");
    expect(hints).toContain("建议合并：");
    expect(hints).toContain("甲".repeat(40) + "…");
    expect(hints).not.toContain("甲".repeat(41));
    expect(hints).toContain("（替换 " + "乙".repeat(40) + "…）");
    expect(hints).not.toContain("乙".repeat(41));
    expect(hints).toMatch(/<button[^>]*class="btn sm primary"[^>]*>合并<\/button>/);
    expect(html).not.toContain("onclick=");
  });
});

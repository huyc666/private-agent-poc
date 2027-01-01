import { describe, expect, it, vi } from "vitest";
import { memoriesPath } from "../../ui/memory/api.js";
import { createMemoryStore } from "../../ui/memory/state.js";
import type {
  ApiInit,
  ApiResult,
  MemoryHost,
  MemoryRow,
  MergePair,
} from "../../ui/memory/types.js";

interface Call {
  path: string;
  init?: ApiInit;
}

type Reply = ApiResult<unknown> | Error;

function ok<T>(data: T): ApiResult<T> {
  return { ok: true, status: 200, data };
}

function fail(status: number): ApiResult<never> {
  return { ok: false, status, data: null };
}

function fakeHost(replies: Reply[]) {
  const calls: Call[] = [];
  const toasts: string[] = [];
  let unauthorized = 0;
  const queue = [...replies];
  const host: MemoryHost = {
    api: async <T,>(path: string, init?: ApiInit): Promise<ApiResult<T>> => {
      calls.push({ path, init });
      const next = queue.shift();
      if (!next) throw new Error(`unexpected api call: ${path}`);
      if (next instanceof Error) throw next;
      return next as ApiResult<T>;
    },
    toast: (message: string) => {
      toasts.push(message);
    },
    onUnauthorized: () => {
      unauthorized += 1;
    },
  };
  return { host, calls, toasts, unauthorized: () => unauthorized };
}

function dialogs(prompts: Array<string | null> = [], confirms: boolean[] = []) {
  const promptMessages: string[] = [];
  const confirmMessages: string[] = [];
  const promptQueue = [...prompts];
  const confirmQueue = [...confirms];
  vi.stubGlobal("prompt", (message: string) => {
    promptMessages.push(message);
    return promptQueue.length ? promptQueue.shift()! : null;
  });
  vi.stubGlobal("confirm", (message: string) => {
    confirmMessages.push(message);
    return confirmQueue.length ? Boolean(confirmQueue.shift()) : false;
  });
  return { promptMessages, confirmMessages };
}

const SAMPLE: MemoryRow[] = [
  {
    id: 1,
    user_id: "u1",
    content: "喜欢喝龙井",
    category: "fact",
    updated: 1767225600,
    enabled: true,
  },
];

async function flush(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("memory slice api path", () => {
  it("builds the legacy query string with enabled before category and only when non-empty", () => {
    expect(memoriesPath({ enabled: "", category: "" })).toBe("/api/memories");
    expect(memoriesPath({ enabled: "1", category: "" })).toBe(
      "/api/memories?enabled=1");
    expect(memoriesPath({ enabled: "", category: "preference" })).toBe(
      "/api/memories?category=preference");
    expect(memoriesPath({ enabled: "0", category: "fact" })).toBe(
      "/api/memories?enabled=0&category=fact");
  });
});

describe("memory slice load", () => {
  it("queries list with active filters and then loads merge hints", async () => {
    const pair: MergePair = { keep: SAMPLE[0], drop: SAMPLE[0] };
    const host = fakeHost([ok(SAMPLE), ok([pair])]);
    dialogs();
    const store = createMemoryStore(host.host);
    store.filters.enabled = "1";
    store.filters.category = "fact";
    await store.load();
    await flush();
    expect(host.calls[0]).toEqual({
      path: "/api/memories?enabled=1&category=fact",
      init: undefined,
    });
    expect(host.calls[1].path).toBe("/api/memories/similar");
    expect(store.rows).toEqual(SAMPLE);
    expect(store.mergePairs).toEqual([pair]);
    expect(host.toasts).toEqual([]);
    expect(host.unauthorized()).toBe(0);
  });

  it("treats a non-array list and non-array similar payload as empty", async () => {
    const host = fakeHost([ok({ nope: true }), ok({ also: "nope" })]);
    const store = createMemoryStore(host.host);
    await store.load();
    await flush();
    expect(store.rows).toEqual([]);
    expect(store.mergePairs).toEqual([]);
    expect(host.toasts).toEqual([]);
  });

  it("routes 401 to onUnauthorized without toast or merge hint request", async () => {
    const host = fakeHost([fail(401)]);
    const store = createMemoryStore(host.host);
    await store.load();
    await flush();
    expect(host.unauthorized()).toBe(1);
    expect(host.toasts).toEqual([]);
    expect(host.calls.map((call) => call.path)).toEqual(["/api/memories"]);
    expect(store.rows).toEqual([]);
  });

  it("toasts legacy copy on non-401 failures and thrown transport errors", async () => {
    const serverError = fakeHost([fail(500)]);
    const first = createMemoryStore(serverError.host);
    await first.load();
    expect(serverError.toasts).toEqual(["加载记忆列表失败"]);
    expect(serverError.unauthorized()).toBe(0);
    expect(serverError.calls).toHaveLength(1);

    const offline = fakeHost([new Error("offline")]);
    const second = createMemoryStore(offline.host);
    await second.load();
    expect(offline.toasts).toEqual(["加载记忆列表失败"]);
    expect(offline.unauthorized()).toBe(0);
    expect(offline.calls).toHaveLength(1);
  });

  it("keeps rows when merge hint loading fails and warns instead of toasting", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const offline = fakeHost([ok(SAMPLE), new Error("similar offline")]);
    const store = createMemoryStore(offline.host);
    await store.load();
    await flush();
    expect(store.rows).toEqual(SAMPLE);
    expect(store.mergePairs).toEqual([]);
    expect(offline.toasts).toEqual([]);
    expect(warn).toHaveBeenCalledWith("合并建议加载失败", expect.any(Error));

    const denied = fakeHost([ok(SAMPLE), fail(500)]);
    const second = createMemoryStore(denied.host);
    await second.load();
    await flush();
    expect(second.rows).toEqual(SAMPLE);
    expect(second.mergePairs).toEqual([]);
    expect(denied.toasts).toEqual([]);
    expect(denied.unauthorized()).toBe(0);
  });
});

describe("memory slice create", () => {
  it("prompts verbatim, defaults blank category to fact, posts and reloads", async () => {
    const answers = dialogs(["我喜欢中文回复", ""]);
    const host = fakeHost([ok({ id: 7 }), ok([]), ok([])]);
    const store = createMemoryStore(host.host);
    await store.create();
    await flush();
    expect(answers.promptMessages).toEqual([
      "输入记忆内容（如「我喜欢中文回复」）：",
      "输入类别（preference/fact/project/context，默认 fact）：",
    ]);
    expect(host.calls[0].path).toBe("/api/memories");
    expect(host.calls[0].init).toEqual({
      method: "POST",
      body: JSON.stringify({ content: "我喜欢中文回复", category: "fact" }),
    });
    expect(host.toasts).toEqual(["已创建"]);
    expect(host.calls[1].path).toBe("/api/memories");
    expect(host.calls[2].path).toBe("/api/memories/similar");
  });

  it("sends nothing on empty or cancelled content", async () => {
    for (const answer of ["", null]) {
      const answers = dialogs([answer]);
      const host = fakeHost([]);
      await createMemoryStore(host.host).create();
      expect(host.calls).toEqual([]);
      expect(host.toasts).toEqual([]);
      expect(answers.promptMessages).toHaveLength(1);
    }
  });

  it("uses fact when the category prompt is cancelled or blank", async () => {
    for (const category of ["", null]) {
      const answers = dialogs(["内容", category]);
      const host = fakeHost([ok({ id: 1 }), ok([]), ok([])]);
      await createMemoryStore(host.host).create();
      await flush();
      expect(host.calls[0].init).toEqual({
        method: "POST",
        body: JSON.stringify({ content: "内容", category: "fact" }),
      });
    }
  });

  it("toasts legacy failure copy without reloading on rejected or thrown post", async () => {
    for (const reply of [fail(400), new Error("offline")]) {
      const answers = dialogs(["内容", "project"]);
      const host = fakeHost([reply]);
      await createMemoryStore(host.host).create();
      expect(host.toasts).toEqual(["创建失败"]);
      expect(host.calls).toHaveLength(1);
    }
  });
});

describe("memory slice update and remove", () => {
  it("edits with PATCH payload and reloads on success", async () => {
    const answers = dialogs(["新内容"]);
    const host = fakeHost([ok({}), ok([]), ok([])]);
    const store = createMemoryStore(host.host);
    await store.update(42);
    await flush();
    expect(answers.promptMessages).toEqual(["编辑记忆内容："]);
    expect(host.calls[0]).toEqual({
      path: "/api/memories/42",
      init: { method: "PATCH", body: JSON.stringify({ content: "新内容" }) },
    });
    expect(host.toasts).toEqual(["已更新"]);
    expect(host.calls[1].path).toBe("/api/memories");
  });

  it("does not PATCH on cancelled or empty edit", async () => {
    for (const answer of ["", null]) {
      const answers = dialogs([answer]);
      const host = fakeHost([]);
      await createMemoryStore(host.host).update(42);
      expect(host.calls).toEqual([]);
      expect(host.toasts).toEqual([]);
    }
  });

  it("toasts legacy copy and skips reload when edit fails", async () => {
    for (const reply of [fail(404), new Error("offline")]) {
      const answers = dialogs(["新内容"]);
      const host = fakeHost([reply]);
      await createMemoryStore(host.host).update(42);
      expect(host.toasts).toEqual(["更新失败"]);
      expect(host.calls).toHaveLength(1);
    }
  });

  it("confirms verbatim, deletes without body and reloads", async () => {
    const answers = dialogs([], [true]);
    const host = fakeHost([ok({}), ok([]), ok([])]);
    const store = createMemoryStore(host.host);
    await store.remove(9);
    await flush();
    expect(answers.confirmMessages).toEqual(["确认删除该记忆？"]);
    expect(host.calls[0].path).toBe("/api/memories/9");
    expect(host.calls[0].init).toEqual({ method: "DELETE" });
    expect(host.toasts).toEqual(["已删除"]);
    expect(host.calls[1].path).toBe("/api/memories");
  });

  it("sends nothing when delete is declined and toasts on failure", async () => {
    const declined = dialogs([], [false]);
    const host = fakeHost([]);
    await createMemoryStore(host.host).remove(9);
    expect(host.calls).toEqual([]);
    expect(declined.confirmMessages).toEqual(["确认删除该记忆？"]);

    for (const reply of [fail(500), new Error("offline")]) {
      const answers = dialogs([], [true]);
      const failing = fakeHost([reply]);
      await createMemoryStore(failing.host).remove(9);
      expect(failing.toasts).toEqual(["删除失败"]);
      expect(failing.calls).toHaveLength(1);
    }
  });
});

describe("memory slice merge", () => {
  it("confirms with keep id and drop count, posts merge payload and reloads", async () => {
    const answers = dialogs([], [true]);
    const host = fakeHost([ok({}), ok([]), ok([])]);
    const store = createMemoryStore(host.host);
    await store.merge(7, [3, 4]);
    await flush();
    expect(answers.confirmMessages).toEqual(["确认合并？保留记忆 7，删除 2 条。"]);
    expect(host.calls[0]).toEqual({
      path: "/api/memories/merge",
      init: {
        method: "POST",
        body: JSON.stringify({ keep_id: 7, merge_from_ids: [3, 4] }),
      },
    });
    expect(host.toasts).toEqual(["已合并"]);
    expect(host.calls[1].path).toBe("/api/memories");
  });

  it("sends nothing when merge is declined and toasts on failure", async () => {
    const declined = dialogs([], [false]);
    const host = fakeHost([]);
    await createMemoryStore(host.host).merge(7, [3]);
    expect(host.calls).toEqual([]);
    expect(declined.confirmMessages).toEqual(["确认合并？保留记忆 7，删除 1 条。"]);

    for (const reply of [fail(409), new Error("offline")]) {
      const answers = dialogs([], [true]);
      const failing = fakeHost([reply]);
      await createMemoryStore(failing.host).merge(7, [3]);
      expect(failing.toasts).toEqual(["合并失败"]);
      expect(failing.calls).toHaveLength(1);
    }
  });
});

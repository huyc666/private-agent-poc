import { reactive } from "vue";
import {
  createMemory,
  deleteMemory,
  listMemories,
  mergeMemories,
  similarMemories,
  updateMemory,
} from "./api.js";
import type { MemoryFilters, MemoryHost, MemoryRow, MergePair } from "./types.js";

function promptText(message: string): string | null {
  return typeof globalThis.prompt === "function" ? globalThis.prompt(message) : null;
}

function confirmText(message: string): boolean {
  return typeof globalThis.confirm === "function" ? globalThis.confirm(message) : false;
}

export function createMemoryStore(host: MemoryHost) {
  async function loadMergeHints(): Promise<void> {
    let pairs: MergePair[] = [];
    try {
      const response = await similarMemories(host);
      if (response.ok && Array.isArray(response.data)) pairs = response.data;
    } catch (error) {
      console.warn("合并建议加载失败", error);
    }
    store.mergePairs = pairs;
  }

  async function load(): Promise<void> {
    store.loading = true;
    try {
      let result;
      try {
        result = await listMemories(host, store.filters);
      } catch (error) {
        host.toast("加载记忆列表失败");
        return;
      }
      if (result.status === 401) {
        host.onUnauthorized();
        return;
      }
      if (!result.ok) {
        host.toast("加载记忆列表失败");
        return;
      }
      store.rows = Array.isArray(result.data) ? result.data : [];
      void loadMergeHints();
    } finally {
      store.loading = false;
    }
  }

  async function create(): Promise<void> {
    const content = promptText("输入记忆内容（如「我喜欢中文回复」）：");
    if (!content) return;
    const category = promptText("输入类别（preference/fact/project/context，默认 fact）：") || "fact";
    let ok = false;
    try {
      ok = (await createMemory(host, content, category)).ok;
    } catch (error) {
      ok = false;
    }
    if (ok) {
      host.toast("已创建");
      await load();
    } else {
      host.toast("创建失败");
    }
  }

  async function update(id: number | string): Promise<void> {
    const content = promptText("编辑记忆内容：");
    if (!content) return;
    let ok = false;
    try {
      ok = (await updateMemory(host, id, content)).ok;
    } catch (error) {
      ok = false;
    }
    if (ok) {
      host.toast("已更新");
      await load();
    } else {
      host.toast("更新失败");
    }
  }

  async function remove(id: number | string): Promise<void> {
    if (!confirmText("确认删除该记忆？")) return;
    let ok = false;
    try {
      ok = (await deleteMemory(host, id)).ok;
    } catch (error) {
      ok = false;
    }
    if (ok) {
      host.toast("已删除");
      await load();
    } else {
      host.toast("删除失败");
    }
  }

  async function merge(
    keepId: number | string,
    dropIds: Array<number | string>,
  ): Promise<void> {
    if (!confirmText(`确认合并？保留记忆 ${keepId}，删除 ${dropIds.length} 条。`)) return;
    let ok = false;
    try {
      ok = (await mergeMemories(host, keepId, dropIds)).ok;
    } catch (error) {
      ok = false;
    }
    if (ok) {
      host.toast("已合并");
      await load();
    } else {
      host.toast("合并失败");
    }
  }

  const store = reactive({
    rows: [] as MemoryRow[],
    mergePairs: [] as MergePair[],
    filters: { enabled: "", category: "" } as MemoryFilters,
    loading: false,
    load,
    create,
    update,
    remove,
    merge,
  });
  return store;
}

export type MemoryStore = ReturnType<typeof createMemoryStore>;

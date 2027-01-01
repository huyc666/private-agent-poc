import { createApp, type App } from "vue";
import MemoryView from "./MemoryView.vue";
import { createMemoryStore } from "./state.js";
import type { MemoryHost } from "./types.js";

export interface MemoryAppHandle {
  mount(el: Element | string): void;
  load(): Promise<void>;
  unmount(): void;
}

export function createMemoryApp(host: MemoryHost): MemoryAppHandle {
  const store = createMemoryStore(host);
  let app: App<Element> | null = null;

  return {
    mount(el: Element | string): void {
      const target = typeof el === "string" ? document.querySelector(el) : el;
      if (!target) throw new Error("memoryApp mount target not found");
      if (app) return;
      app = createApp(MemoryView, { store });
      app.mount(target);
    },
    load(): Promise<void> {
      return store.load();
    },
    unmount(): void {
      if (!app) return;
      app.unmount();
      app = null;
    },
  };
}

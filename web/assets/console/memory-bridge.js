/* PLAN 24.3：记忆管理 Vue 垂直切片的 legacy 侧桥接。
   依赖方向单向：console/main.js → memory-bridge.js → 动态 import dist/memory.js；
   不 import Vue，也不 import legacy api.js/auth.js（host 由调用方注入）。 */
let host = null;
let app = null;
let loadPromise = null;

export function initMemoryView(nextHost) {
  host = nextHost;
}

function showFallback() {
  host.toast('记忆管理加载失败');
  const root = document.getElementById('memoryApp');
  if (root) root.textContent = '记忆管理加载失败，请刷新页面重试。';
}

async function ensureMemoryApp() {
  if (app) return app;
  if (!loadPromise) {
    loadPromise = (async () => {
      try {
        const module = await import('/assets/dist/memory.js');
        app = module.createMemoryApp(host);
        app.mount(document.getElementById('memoryApp'));
        return app;
      } catch (e) {
        console.warn('记忆管理加载失败', e);
        showFallback();
        loadPromise = null;
        return null;
      }
    })();
  }
  return loadPromise;
}

export async function enterMemoryView() {
  const instance = await ensureMemoryApp();
  if (!instance) return;
  const rows = document.querySelectorAll('#memoryApp #memoryRows tr');
  if (!rows.length) await instance.load();
}

export async function refreshMemoryView() {
  const instance = await ensureMemoryApp();
  if (!instance) return;
  await instance.load();
}

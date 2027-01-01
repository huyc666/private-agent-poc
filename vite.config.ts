import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import vue from "@vitejs/plugin-vue";
import { defineConfig, type Plugin } from "vite";

const root = import.meta.dirname;
const outDir = join(root, "web", "assets", "dist");
const sseEntry = "web/ui/sse.ts";
const memoryEntry = "web/ui/memory/main.ts";
const memoryDir = join(root, "web", "ui", "memory");

function sha256(file: string): string {
  return createHash("sha256").update(readFileSync(file)).digest("hex");
}

function listFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listFiles(full));
    else if (entry.isFile()) out.push(full);
  }
  return out.sort();
}

function manifestPlugin(): Plugin {
  return {
    name: "pap-frontend-manifest",
    apply: "build",
    closeBundle() {
      mkdirSync(outDir, { recursive: true });
      const files: Record<string, string> = {};
      for (const file of listFiles(outDir)) {
        const name = relative(outDir, file).replace(/\\/g, "/");
        if (name === "manifest.json") continue;
        files[name] = sha256(file);
      }
      const sources: Record<string, string> = {
        [sseEntry]: sha256(resolve(root, sseEntry)),
      };
      for (const file of listFiles(memoryDir)) {
        const rel = relative(root, file).replace(/\\/g, "/");
        sources[rel] = sha256(file);
      }
      const manifest = {
        version: 2,
        files,
        sources,
      };
      writeFileSync(
        join(outDir, "manifest.json"),
        JSON.stringify(manifest, null, 2) + "\n",
        "utf8",
      );
    },
  };
}

export default defineConfig({
  publicDir: false,
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
    __VUE_OPTIONS_API__: "false",
    __VUE_PROD_DEVTOOLS__: "false",
    __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: "false",
  },
  plugins: [vue(), manifestPlugin()],
  build: {
    outDir,
    emptyOutDir: true,
    sourcemap: false,
    minify: false,
    target: "es2022",
    lib: {
      entry: {
        "sse.js": resolve(root, sseEntry),
        "memory.js": resolve(root, memoryEntry),
      },
      formats: ["es"],
      fileName: (_format, name) => name,
    },
  },
});

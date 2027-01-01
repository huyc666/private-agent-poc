import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { defineConfig, type Plugin } from "vite";

const root = import.meta.dirname;
const outDir = join(root, "web", "assets", "dist");
const entry = "web/ui/sse.ts";

function sha256(file: string): string {
  return createHash("sha256").update(readFileSync(file)).digest("hex");
}

function manifestPlugin(): Plugin {
  return {
    name: "pap-frontend-manifest",
    apply: "build",
    closeBundle() {
      mkdirSync(outDir, { recursive: true });
      const manifest = {
        version: 1,
        files: { "sse.js": sha256(join(outDir, "sse.js")) },
        sources: { [entry]: sha256(resolve(root, entry)) },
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
  plugins: [manifestPlugin()],
  build: {
    outDir,
    emptyOutDir: true,
    sourcemap: false,
    minify: false,
    target: "es2022",
    lib: {
      entry: resolve(root, entry),
      formats: ["es"],
      fileName: () => "sse.js",
    },
  },
});

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [vue()],
  test: {
    include: ["web/tests/unit/**/*.spec.ts"],
    environment: "node",
    restoreMocks: true,
    unstubGlobals: true,
  },
});

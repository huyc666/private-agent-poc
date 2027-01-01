import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["web/tests/unit/**/*.spec.ts"],
    environment: "node",
    restoreMocks: true,
    unstubGlobals: true,
  },
});

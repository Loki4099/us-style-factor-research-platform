import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const environment = (globalThis as {
  process?: { env?: Record<string, string | undefined> };
}).process?.env;

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5174,
    strictPort: true,
    proxy: {
      "/api/v2": environment?.VITE_API_PROXY_TARGET ?? "http://127.0.0.1:8000",
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: "./src/test/setup.ts",
    css: true,
  },
});

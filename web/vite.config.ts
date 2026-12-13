import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Served by the qa-agents API at /agents/qa/ (one workflow of the aiagentgalaxy.ai portal).
export default defineConfig({
  base: "/agents/qa/",
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:8080" } },
  build: { outDir: "dist", sourcemap: false },
});

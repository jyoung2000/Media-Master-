import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Builds render-check/render.tsx for Node (tools/check_phase2.sh, check_phase3.sh).
// Everything is bundled, so the output runs from any folder.
export default defineConfig({
  plugins: [react()],
  logLevel: "warn",
  publicDir: false,
  ssr: { noExternal: true },
  build: {
    ssr: "render-check/render.tsx",
    target: "node22",
    sourcemap: false,
    emptyOutDir: true,
    rollupOptions: { output: { inlineDynamicImports: true, entryFileNames: "render.mjs" } },
  },
});

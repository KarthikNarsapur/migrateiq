import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { collectorScripts } from "./collector.plugin";

// Static build output only (dist/). The CSP served by CloudFront (infra/modules/web) allows
// script-src 'self' and style-src 'self', so the build must emit external files only:
// no inline scripts, no inline styles, no injected module-preload polyfill.
export default defineConfig({
  plugins: [react(), collectorScripts()],
  envPrefix: "VITE_",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
    assetsInlineLimit: 0,
    cssCodeSplit: false,
    modulePreload: { polyfill: false },
    target: "es2022",
  },
  server: {
    strictPort: true,
  },
});

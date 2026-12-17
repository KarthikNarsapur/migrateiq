import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.ts", "tests/**/*.test.tsx"],
    restoreMocks: true,
    unstubGlobals: true,
    unstubEnvs: true,
    // The CSP test runs a real production build.
    testTimeout: 60_000,
  },
});

import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  base: "./", // packed into the desktop window, see desktop/tauri.conf.json
  build: {
    outDir: "dist",
    emptyOutDir: true,
    target: ["chrome123", "firefox125", "safari17.5"], // light-dark()
    modulePreload: { polyfill: false }, // an inline script, which the content policy forbids
    assetsInlineLimit: 0,
  },
  test: { environment: "jsdom", include: ["test/**/*.test.{ts,tsx}"] },
});

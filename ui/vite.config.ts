import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  base: "./", // the same files are served by minicoder-web and packed into the desktop window
  build: {
    outDir: "../minicoder/web/static",
    emptyOutDir: true,
    target: ["chrome123", "firefox125", "safari17.5"], // light-dark()
    modulePreload: { polyfill: false }, // an inline script, which the content policy forbids
    assetsInlineLimit: 0,
  },
  test: { environment: "jsdom", include: ["test/**/*.test.{ts,tsx}"] },
});

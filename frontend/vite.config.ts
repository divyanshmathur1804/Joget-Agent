import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The build goes into ../static, which web.py serves. Developers need no Node to run the app.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../static", emptyOutDir: true },
});

import path from "path"
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig({
  base: "/",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  server: {
    proxy: {
      // Keep the browser on the Vite origin and pass the same paths to
      // the unified backend that the packaged dashboard uses.
      "/api": { target: "http://127.0.0.1:8000", ws: true },
      "/inf": { target: "http://127.0.0.1:8000" },
    },
  },
  build: {
    license: { fileName: "third-party-licenses.md" },
    outDir: "dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 1600,
    rolldownOptions: {
      output: {
        minify: { compress: { dropConsole: true, dropDebugger: true } },
      },
    },
  },
})

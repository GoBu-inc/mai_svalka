import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const srcDir = decodeURIComponent(new URL("./src", import.meta.url).pathname).replace(
  /^\/([A-Za-z]:\/)/,
  "$1",
);

export default defineConfig({
  plugins: [react()],
  optimizeDeps: {
    include: [
      "react",
      "react-dom",
      "react-router-dom",
      "lucide-react",
      "@radix-ui/react-tabs",
      "@radix-ui/react-dialog",
    ],
  },
  resolve: {
    alias: {
      "@": srcDir,
    },
  },
  server: {
    host: true,
    port: 5173,
    // Windows + Docker bind-mount: inotify не пробрасывает изменения `.tsx`/конфигов,
    // поэтому HMR «не видел» правки. Polling делает обновления автоматическими.
    watch: {
      usePolling: true,
      interval: 500,
    },
    proxy: {
      "/api": {
        target: "http://backend:8000",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },
});

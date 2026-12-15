import { defineConfig } from 'vite';

// Dev: the UI runs on :5173 (an allowed CORS origin) and proxies /api to the backend on :8000.
// VITE_API_BASE (frontend/.env) points the UI directly at the backend; that backend must allow this origin (ALLOWED_ORIGINS).
// The /api proxy below is only the fallback when VITE_API_BASE is empty.
// The production build is served by the backend under /ui, so assets are built with that base path.
export default defineConfig(({ command }) => ({
  base: command === 'build' ? '/ui/' : '/',
  server: {
    port: 5173,
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true } },
  },
}));

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
export default defineConfig({
  plugins: [react()],
  // The Agent serves font files from the same origin (never inline small font slices into CSS),
  // and scripts/preview.mjs inlines the single entry JS/CSS bundle into a standalone offline HTML.
  build: { target: 'es2022', assetsInlineLimit: 0, chunkSizeWarningLimit: 2000 },
  server: { host: '127.0.0.1' },
})

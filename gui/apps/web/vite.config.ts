import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
export default defineConfig({
  plugins: [react()],
  // The Agent serves font files from the same origin. Never inline small font slices into CSS.
  build: {
    target: 'es2022',
    assetsInlineLimit: 0,
    rollupOptions: {
      output: {
        manualChunks(id) {
          const idx = id.lastIndexOf('node_modules')
          if (idx === -1) return
          const sub = id.slice(idx + 'node_modules'.length + 1).replace(/\\/g, '/')
          if (sub.startsWith('katex/')) return 'vendor-katex'
          if (sub.startsWith('lucide-react/')) return 'vendor-icons'
          if (
            sub.startsWith('react-markdown/') ||
            sub.startsWith('remark-') ||
            sub.startsWith('rehype-') ||
            sub.startsWith('unified/') ||
            sub.startsWith('mdast-') ||
            sub.startsWith('hast-') ||
            sub.startsWith('micromark') ||
            sub.startsWith('unist-')
          ) {
            return 'vendor-markdown'
          }
          if (
            sub.startsWith('react/') ||
            sub.startsWith('react-dom/') ||
            sub.startsWith('scheduler/') ||
            sub.startsWith('@tanstack/react-query/') ||
            sub.startsWith('@tanstack/query-core/')
          ) {
            return 'vendor-react'
          }
        },
      },
    },
  },
  server: { host: '127.0.0.1' },
})

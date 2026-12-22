import { defineConfig } from 'vitest/config'
export default defineConfig({
  test: { setupFiles: ['./scripts/test-language.ts'], include: ['packages/**/*.test.ts', 'apps/web/**/*.test.tsx', 'apps/web/**/*.test.ts'] },
})

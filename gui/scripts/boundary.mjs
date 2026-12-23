import { readdirSync, readFileSync } from 'node:fs'
for (const base of ['apps/web/src', 'packages/client/src'])
  for (const path of readdirSync(base, { recursive: true })) {
    if (!/\.tsx?$/.test(path)) continue
    const body = readFileSync(base + '/' + path, 'utf8')
    if (
      /from\s+["'](?:electron|node:|.*\/agent\/)|window\.(?:researchBridge|bridge)\b|require\s*\(/.test(body)
    )
      throw Error('Forbidden dependency ' + path)
  }

// Rebuild from local locked dependencies without querying the network.
import { existsSync, readdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join, resolve } from 'node:path'
const entries = new Map()
function visit(dir, children = true) {
  const pkg = JSON.parse(readFileSync(join(dir, 'package.json'), 'utf8'))
  const key = pkg.name + '@' + pkg.version
  if (entries.has(key)) return
  const nodeDir = dir
  const files = readdirSync(dir, { withFileTypes: true })
    .filter((f) => f.isFile() && /^(licen[sc]e|notice|copying)([.-].*)?$/i.test(f.name))
    .map((f) => f.name)
    .sort()
  // The two npm tarballs refer to the shared MIT license at remarkjs/remark-math@76c14978.
  if (!files.length && ['rehype-katex@7.0.1', 'remark-math@6.0.0'].includes(key)) {
    files.push('remark-math.txt')
    dir = resolve('docs/licenses')
  }
  if (!files.length) throw new Error('Check attribution for ' + key)
  const terms = files.map((f) => readFileSync(join(dir, f), 'utf8').trim()).join('\n\n')
  entries.set(
    key,
    '## ' + key + '\n\n' + (pkg.license || 'See license text') + '\n\n```text\n' + terms + '\n```',
  )
  if (children) for (const name of Object.keys(pkg.dependencies || {})) visit(locate(nodeDir, name))
}
function locate(dir, name) {
  const paths = createRequire(join(dir, 'package.json')).resolve.paths(name) || []
  for (const path of paths)
    if (existsSync(join(path, name, 'package.json'))) return realpathSync(join(path, name))
  throw new Error('Missing dependency ' + name)
}
for (const name of Object.keys(JSON.parse(readFileSync('package.json', 'utf8')).dependencies))
  visit(locate(resolve('.'), name))
visit(locate(resolve('apps/desktop'), 'electron'), false)
const header =
  '# Misaka GUI third-party notices\n\nSee LICENSE, NOTICE and docs/provenance.md for the application and community contributions. Electron and Chromium notices also ship with the Windows application. The bundled Agent carries its own notices.\n'
const text =
  header +
  '\n' +
  [...entries.keys()]
    .sort()
    .map((k) => entries.get(k))
    .join('\n\n') +
  '\n'
const target = 'THIRD_PARTY_NOTICES.md'
if (process.argv.includes('--check')) {
  if (readFileSync(target, 'utf8') !== text) throw new Error('Please regenerate third-party notices.')
} else writeFileSync(target, text)
console.log(entries.size, 'licenses accounted for')

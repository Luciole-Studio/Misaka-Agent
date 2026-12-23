// Produce a no-server example that can be opened by double-clicking.
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
const dist = 'apps/web/dist'
const target = process.argv[2]
if (!target?.endsWith('.html')) throw new Error('Expected an output .html path')
const data = (file, mime) => 'data:' + mime + ';base64,' + readFileSync(join(dist, file), 'base64')
const source = (file) => readFileSync(join(dist, file), 'utf-8')
const brand = data('brand.svg', 'image/svg+xml')
const js = (text) => text.replace(/<\/script/gi, '<\\/script')
const licenses = ['LICENSE', 'NOTICE', 'docs/provenance.md', 'THIRD_PARTY_NOTICES.md']
  .map((path) => readFileSync(path, 'utf-8'))
  .join('\n\n')
const html = source('index.html')
  .replace(/<link[^>]*rel="stylesheet"[^>]+href="(\/assets\/[^"]+)"[^>]*>/g, (_, path) => {
    const css = source(path).replace(
      /url\((\/assets\/[^()]+\.(woff2?|ttf))\)/g,
      (_, file, ext) => 'url(' + data(file, 'font/' + ext) + ')',
    )
    return '<style>' + css + '</style>'
  })
  .replace(
    /<script[^>]+src="(\/assets\/[^"]+)"[^>]*><\/script>/g,
    (_, path) => '<script type="module">' + js(source(path)) + '</script>',
  )
  .replaceAll('./brand.svg', () => brand)
  .replace('</body>', () => '<script type="text/plain" id="licenses">' + js(licenses) + '</script></body>')
if (!html.includes('<script type="module">') || !html.includes('<style>') || html.includes('href="/assets/'))
  throw new Error('Unexpected asset format')
writeFileSync(target, html)

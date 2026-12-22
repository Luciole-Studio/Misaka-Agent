import { compileFromFile } from 'json-schema-to-typescript'
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
const schema = fileURLToPath(
  new URL('../../contracts/gui/v1/schema.json', import.meta.url),
)
const dest = fileURLToPath(
  new URL('../packages/client/src/generated.ts', import.meta.url),
)
const types = await compileFromFile(schema, {
  additionalProperties: false,
  style: { singleQuote: true, semi: false },
})
if (process.argv.includes('--check')) {
  if (readFileSync(dest, 'utf8').replaceAll('\r\n', '\n') !== types)
    throw Error('API 类型与 schema 不符，请更新生成文件')
} else writeFileSync(dest, types)

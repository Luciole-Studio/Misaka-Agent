import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { buildReport, main, type I18nReport } from '../../scripts/check-i18n.mjs'

const repo = fileURLToPath(new URL('../..', import.meta.url))
const dictionarySource = readFileSync(join(repo, 'apps/web/src/translations.ts'), 'utf8')
const untranslatedFixture = readFileSync(join(repo, 'scripts/fixtures/i18n/untranslated/Demo.tsx'), 'utf8')
const translatedFixture = readFileSync(join(repo, 'scripts/fixtures/i18n/translated/Demo.tsx'), 'utf8')
const temporaryDirectories: string[] = []

afterEach(() => {
  vi.restoreAllMocks()
  for (const directory of temporaryDirectories.splice(0)) rmSync(directory, { recursive: true, force: true })
})

function fixture(files: Record<string, string>, allowlist: unknown[] = []) {
  const directory = mkdtempSync(join(tmpdir(), 'misaka-i18n-'))
  temporaryDirectories.push(directory)
  const contents: Record<string, string> = {
    'apps/web/src/translations.ts': dictionarySource,
    'scripts/i18n-allowlist.json': JSON.stringify({ version: 1, entries: allowlist }, null, 2),
    ...files,
  }
  for (const [file, text] of Object.entries(contents)) {
    const path = join(directory, file)
    mkdirSync(dirname(path), { recursive: true })
    writeFileSync(path, text, 'utf8')
  }
  return directory
}

function reportFor(directory: string): I18nReport {
  return buildReport({
    cwd: directory,
    root: 'apps/web/src',
    dictionary: 'apps/web/src/translations.ts',
    allowlist: 'scripts/i18n-allowlist.json',
  })
}

function runQuiet(directory: string, args: string[]) {
  vi.spyOn(console, 'log').mockImplementation(() => {})
  vi.spyOn(console, 'error').mockImplementation(() => {})
  return main(args, directory)
}

describe('check-i18n', () => {
  it('finds JSX text and visible attributes while ignoring comments, code blocks and technical attributes', () => {
    const directory = fixture({
      'apps/web/src/Demo.tsx': `
        export const Demo = () => (
          <main title="真实标题" aria-label="真实标签">
            {/* 注释中的中文 */}
            <p>真实界面文本</p>
            <input value="内部值中文" />
            <pre><code>{'中文代码示例'}</code></pre>
            <pre>中文代码块文本</pre>
            <button onClick={() => '内部模式'} />
          </main>
        )
      `,
    })
    const report = reportFor(directory)
    expect(report.candidates.map((candidate) => candidate.text).sort()).toEqual(
      ['真实界面文本', '真实标签', '真实标题'].sort(),
    )
    expect(report.candidates.every((candidate) => candidate.category === 'needs-translation')).toBe(true)
    expect(report.candidates.map((candidate) => candidate.text)).not.toContain('内部模式')
    expect(report.candidates.find((candidate) => candidate.text === '真实标题')?.kind).toBe('jsx-attribute')
    expect(report.candidates.find((candidate) => candidate.text === '真实界面文本')?.kind).toBe('jsx-text')
  })

  it('classifies dictionary coverage, conditional text, templates, dynamic state and errors', () => {
    const directory = fixture({
      'apps/web/src/Dynamic.tsx': `
        const [status] = useState('等待处理')
        const labels = { ready: '准备完成' }
        export const Demo = ({ ready, count }: { ready: boolean; count: number }) => (
          <section>
            <span>{tr('设置')}</span>
            <span>{tr('词典缺失')}</span>
            <span>{ready ? '已经就绪' : '仍在等待'}</span>
            <span>{\`共 \${count} 条\`}</span>
            <span>{status}</span>
            <span>{labels.ready}</span>
            <button onClick={() => notice('操作失败提示')} />
          </section>
        )
        export function fail() { throw Error('需要人工确认的错误') }
      `,
    })
    const report = reportFor(directory)
    const byText = new Map(report.candidates.map((candidate) => [candidate.text, candidate]))
    expect(byText.get('设置')).toMatchObject({ category: 'covered', blocking: false, kind: 'tr' })
    expect(byText.get('词典缺失')).toMatchObject({ category: 'needs-translation', kind: 'tr' })
    expect(byText.get('已经就绪')).toMatchObject({ category: 'needs-translation', kind: 'jsx-expression' })
    expect(byText.get('仍在等待')).toMatchObject({ category: 'needs-translation', kind: 'jsx-expression' })
    expect(byText.get('共 ${…} 条')).toMatchObject({ category: 'needs-translation', kind: 'jsx-expression' })
    expect(byText.get('等待处理')).toMatchObject({ category: 'needs-translation', kind: 'state' })
    expect(byText.get('准备完成')).toMatchObject({ category: 'needs-translation', kind: 'dynamic' })
    expect(byText.get('需要人工确认的错误')).toMatchObject({ category: 'manual-review', blocking: true })
    expect(byText.get('操作失败提示')).toMatchObject({ category: 'needs-translation', kind: 'ui-message' })
  })

  it('excludes tests, fixtures and the example source file explicitly', () => {
    const directory = fixture({
      'apps/web/src/Demo.test.tsx': 'export const Demo = () => <p>测试中文</p>',
      'apps/web/src/__fixtures__/sample.tsx': 'export const Demo = () => <p>夹具中文</p>',
      'apps/web/src/examples.ts': "export const answer = '示例原文中文'",
    })
    const report = reportFor(directory)
    expect(report.candidates).toEqual([])
    expect(report.exclusions.map((entry) => entry.file)).toEqual([
      'apps/web/src/Demo.test.tsx',
      'apps/web/src/__fixtures__/sample.tsx',
      'apps/web/src/examples.ts',
    ])
    expect(runQuiet(directory, ['--check'])).toBe(0)
  })

  it('fails --check for unresolved UI and passes after translation plus an exact reasoned allowlist', () => {
    const directory = fixture({
      'apps/web/src/Demo.tsx': untranslatedFixture,
    })
    expect(runQuiet(directory, ['--check'])).toBe(1)

    writeFileSync(join(directory, 'apps/web/src/Demo.tsx'), translatedFixture, 'utf8')
    writeFileSync(
      join(directory, 'scripts/i18n-allowlist.json'),
      JSON.stringify({
        version: 1,
        entries: [
          {
            file: 'apps/web/src/Demo.tsx',
            text: '内部标记',
            reason: '测试夹具明确保留的内部标记',
            category: 'non-ui',
          },
        ],
      }),
      'utf8',
    )
    expect(runQuiet(directory, ['--check'])).toBe(0)
    expect(reportFor(directory).candidates.find((candidate) => candidate.text === '内部标记')).toMatchObject({
      category: 'non-ui',
      allowlisted: true,
      blocking: false,
    })
  })

  it('rejects allowlist entries without a reason instead of silently ignoring text', () => {
    const directory = fixture({ 'apps/web/src/Demo.tsx': `export const Demo = () => <p>需要翻译</p>` }, [
      { file: 'apps/web/src/Demo.tsx', text: '需要翻译', category: 'non-ui' },
    ])
    expect(runQuiet(directory, ['--check'])).toBe(2)
  })

  it('rejects glob allowlists so exclusions stay exact and reviewable', () => {
    const directory = fixture({ 'apps/web/src/Demo.tsx': `export const Demo = () => <p>需要翻译</p>` }, [
      {
        file: 'apps/web/src/*.tsx',
        text: '需要翻译',
        reason: '测试通配符应被拒绝',
        category: 'non-ui',
      },
    ])
    expect(runQuiet(directory, ['--check'])).toBe(2)
  })

  it('writes byte-for-byte deterministic JSON and Markdown reports', () => {
    const directory = fixture({
      'apps/web/src/Demo.tsx': `export const Demo = () => <p title="标题">确定性文本 {tr('设置')}</p>`,
    })
    expect(runQuiet(directory, ['--report'])).toBe(0)
    const jsonPath = join(directory, 'reports/i18n.json')
    const markdownPath = join(directory, 'reports/i18n.md')
    const firstJson = readFileSync(jsonPath, 'utf8')
    const firstMarkdown = readFileSync(markdownPath, 'utf8')
    expect(runQuiet(directory, ['--report'])).toBe(0)
    expect(readFileSync(jsonPath, 'utf8')).toBe(firstJson)
    expect(readFileSync(markdownPath, 'utf8')).toBe(firstMarkdown)
  })

  it('inventories real repository UI without changing the dictionary', () => {
    const report = buildReport({
      cwd: repo,
      root: 'apps/web/src',
      dictionary: 'apps/web/src/translations.ts',
      allowlist: 'scripts/i18n-allowlist.json',
    })
    expect(report.dictionary.keys).toBeGreaterThanOrEqual(567)
    expect(report.summary.candidates).toBeGreaterThan(100)
    expect(
      report.candidates.find(
        (candidate) =>
          candidate.file === 'apps/web/src/ActionCard.tsx' &&
          candidate.text === '导出当前可见的对话，可能包含已选文献摘录。请核对内容后分享。',
      ),
    ).toMatchObject({ category: 'covered', blocking: false, kind: 'tr' })
    expect(
      report.candidates.find(
        (candidate) => candidate.file === 'apps/web/src/LanguagePicker.tsx' && candidate.text === '简体中文',
      ),
    ).toMatchObject({ category: 'non-ui', allowlisted: true, blocking: false })
    expect(report.exclusions).toContainEqual({
      file: 'apps/web/src/examples.ts',
      reason: '示例材料与示例原文，不作为界面翻译候选',
    })
  })
})

describe('check-i18n dynamic lookups and returned messages', () => {
  it('flags tr() table lookups whose values are missing from the dictionary and passes once translated', () => {
    const source = `
      const labels: Record<string, string> = { adopt: '未收录操作', pin: '固定版本' }
      const label = (id: string) => tr(labels[id])
      export const Demo = ({ id }: { id: string }) => <span>{label(id)}</span>
      export function validate() { return '请填写名称。' }
    `
    const directory = fixture({ 'apps/web/src/Dynamic.tsx': source })
    const report = reportFor(directory)
    expect(report.candidates.find((candidate) => candidate.text === '未收录操作')).toMatchObject({
      kind: 'tr-table',
      category: 'needs-translation',
      blocking: true,
      reason: '经 tr() 动态查表的记录值不在词典中',
    })
    expect(report.candidates.find((candidate) => candidate.text === '固定版本')).toMatchObject({
      kind: 'tr-table',
      category: 'covered',
      blocking: false,
    })
    expect(report.candidates.find((candidate) => candidate.text === '请填写名称。')).toMatchObject({
      kind: 'function-return',
      category: 'needs-translation',
      blocking: true,
    })
    expect(runQuiet(directory, ['--check'])).toBe(1)

    writeFileSync(join(directory, 'apps/web/src/translations.ts'), dictionaryFixture, 'utf8')
    writeFileSync(
      join(directory, 'apps/web/src/Dynamic.tsx'),
      source.replace("return '请填写名称。'", "return tr('请填写名称。')"),
      'utf8',
    )
    const resolved = reportFor(directory)
    expect(resolved.candidates.every((candidate) => !candidate.blocking)).toBe(true)
    expect(resolved.candidates.map((candidate) => candidate.kind)).not.toContain('function-return')
    expect(resolved.candidates.find((candidate) => candidate.text === '未收录操作')?.kind).toBe('tr-table')
    expect(runQuiet(directory, ['--check'])).toBe(0)
  })
})

const dictionaryFixture = [
  dictionarySource.trimEnd().slice(0, -1),
  "  '未收录操作': ['Unlisted operation', '未収録の操作'],",
  "  '请填写名称。': ['Enter a name.', '名前を入力してください。'],",
  '}',
  '',
].join('\n')

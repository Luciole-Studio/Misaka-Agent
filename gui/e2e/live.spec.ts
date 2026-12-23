import { expect, test, type Page } from '@playwright/test'
import { spawn, execFileSync } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { resolve, join } from 'node:path'
import { readFile } from 'node:fs/promises'
const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
const python =
  process.env.MISAKA_TEST_PYTHON ||
  join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
let stop: undefined | (() => Promise<void>)
const shotDir = process.env.EVIDENCE_PATH
async function enter(page: Page, research = false) {
  const proc = spawn(python, ['e2e/service.py', root, research ? 'research' : 'local'], {
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const pipe = createInterface(proc.stdout)
  const error: string[] = []
  stop = async () => {
    if (proc.exitCode === null) {
      proc.stdin.end('\n')
      await once(proc, 'close')
    }
    pipe.close()
    expect(error).toEqual([])
  }
  const [line] = await Promise.race([
    once(pipe, 'line'),
    once(proc, 'exit').then(([code]) => {
      throw Error('Service exited ' + code)
    }),
  ])
  const { origin, pairCode } = JSON.parse(line)
  page.on('pageerror', (e) => error.push(e.message))
  page.on('response', (r) => {
    if (r.status() >= 400) console.log(r.status(), new URL(r.url()).pathname)
  })
  await page.goto(origin)
  await page.getByLabel('配对码').fill(pairCode)
  await page.getByRole('button', { name: '连接工作台' }).click()
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
}
test.afterEach(async () => {
  await stop?.()
  stop = undefined
})
test('live UI: import, offline query, citations, reload, export, new project isolation', async ({ page }) => {
  await enter(page)
  const docs = [
    '临河县志载，七月初三大雨持续。南门外河水上升三尺，舟行市中。',
    '清溪县志，七月初五东乡堤决，大雨不停，仓中储粮一并转运。',
  ]
  await page.getByLabel('研究问题').fill('七月 大雨')
  await page.locator('input[type=file]').setInputFiles(
    docs.map((t, i) => ({
      name: (i ? '清溪' : '临河') + '县志.md',
      mimeType: 'text/markdown',
      buffer: Buffer.from(t),
    })),
  )
  await expect(page.getByText('已导入 2 份材料')).toBeVisible({ timeout: 10000 })
  await expect(page.getByLabel('研究问题')).toHaveValue('七月 大雨')
  await expect(page.locator('.composer .file-chip')).toHaveCount(2)
  const submitted = page.waitForResponse(
    (r) => r.url().endsWith('/commands') && r.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '发送', exact: true }).click()
  const response = await submitted
  const command = response.request().postDataJSON()
  expect(command).toMatchObject({ action: 'extract', text: '七月 大雨' })
  expect(command.sourceIds).toHaveLength(2)
  const receipt = await response.json()
  expect(receipt.status).toMatch(/^(accepted|completed)$/)
  await expect
    .poll(
      () =>
        page.evaluate(async (id) => {
          const response = await fetch('/api/v1/receipts/' + id, {
            headers: { Authorization: 'Bearer ' + sessionStorage.getItem('pair') },
          })
          return (await response.json()).status
        }, receipt.requestId),
      { message: 'local extract receipt reaches completed', timeout: 30000 },
    )
    .toBe('completed')
  await expect(page.getByText('本地检索 · 原文摘录')).toBeVisible({ timeout: 10000 })
  await page.getByRole('button', { name: '多窗', exact: true }).click()
  await expect(page.getByLabel('原文预览')).toBeVisible()
  await page.getByRole('button', { name: '专注', exact: true }).click()
  await expect(page.getByLabel('原文预览')).toHaveCount(0)
  await page.getByRole('button', { name: '材料 2 · 第 1 页' }).click()
  await expect(page.getByLabel('原文预览')).toContainText('东乡堤决')
  if (shotDir) await page.screenshot({ path: join(shotDir, 'local-reading.png') })
  await page.getByRole('button', { name: '关闭原文' }).click()
  await page.getByLabel('研究问题').fill('下一条问题')
  await page.reload()
  await expect(page.getByLabel('研究问题')).toHaveValue('下一条问题')
  await expect(page.getByText('本地检索 · 原文摘录')).toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出笔记' }).click()
  expect((await download).suggestedFilename()).toContain('.md')
  await page.getByRole('button', { name: '新建项目' }).click()
  await page.getByLabel('项目名称').fill('中文项目 乙')
  await page.getByRole('button', { name: '创建项目' }).click()
  await page
    .getByRole('button', { name: /材料库/ })
    .first()
    .click()
  await expect(page.getByText('选择本机文件')).toBeVisible()
  await expect(page.getByText('临河县志.md')).toHaveCount(0)
})
test('live UI: six-page handoff, revision, Word and return to the source after reload', async ({ page }) => {
  await enter(page)
  const click = (name: string) => page.getByRole('button', { name, exact: true }).first().click()
  await click('共读与研究')
  await click('打开六页示例')
  await click('第 5 页')
  await expect(page.getByText(/外来流民因无本地户籍/).first()).toBeVisible()
  await page.getByLabel('个人批注').fill('编者可能故意隐瞒 · 私注 Q7X')
  await page.getByLabel('我的问题').fill('分母包含哪些人？')
  await click('保存私注')
  await click('请研究组考虑')
  const choice = page.getByLabel('提交问题 · 第 5 页')
  await expect(choice).not.toBeChecked()
  await choice.check()
  if (shotDir) await page.screenshot({ path: join(shotDir, 'desk-plan.png') })
  const planning = page.waitForRequest((r) => r.url().endsWith('/desk') && r.method() === 'POST')
  await click('生成计划')
  const body = (await planning).postDataJSON()
  expect(body).toMatchObject({
    practice: true,
    mode: 'standard',
    limit: 0,
    chosen: [{ part: 'question', value: '分母包含哪些人？' }],
  })
  expect(JSON.stringify(body)).not.toContain('Q7X')
  await click('批准并开始')
  await click('材料 1 · 第 5 页')
  await expect(page.getByLabel('原文预览')).toContainText('外来流民')
  if (shotDir) await page.screenshot({ path: join(shotDir, 'desk-proof.png') })
  await click('关闭原文')
  await click('编辑正文')
  const editor = page.getByLabel('稿件正文')
  const before = await editor.inputValue()
  expect(before).toContain('90%')
  expect(before).not.toContain('Q7X')
  await editor.fill(before + '\n\n作者复核过分母 [1:5]。')
  await click('保存新版本')
  await expect(page.getByText(/作者复核过分母/).first()).toBeVisible()
  await click('采用此版')
  await expect(page.getByText('已采用第 2 版')).toBeVisible()
  const download = page.waitForEvent('download')
  await click('导出 Word')
  const doc = await download
  expect(doc.suggestedFilename()).toMatch(/\.docx$/)
  const file = await doc.path()
  expect((await readFile(file)).subarray(0, 2).toString()).toBe('PK')
  if (shotDir) await doc.saveAs(join(shotDir, 'desk-author.docx'))
  await page.reload()
  await expect(page.getByText('已采用第 2 版')).toBeVisible()
  await expect(page.getByText(/作者复核过分母/).first()).toBeVisible()
  if (shotDir) await page.screenshot({ path: join(shotDir, 'desk-reopen.png') })
  await click('带回重读')
  await expect(page.getByLabel('个人批注')).toBeVisible()
  await click('设为仅本机阅读')
  await click('确认仅本机阅读')
  await expect(page.getByRole('button', { name: '仅本机阅读 · 更改' })).toBeVisible()
  await click('当前研究')
  await click('撤回授权')
  await click('确认撤回')
  await page.getByText(/第 2 版 · 作者.*曾采用/).click()
  await expect(page.getByText(/作者复核过分母/).first()).toBeVisible()
  await expect(page.getByRole('button', { name: '导出 Word' })).toHaveCount(0)
})
test('live UI: only a chosen question changes the reply over the local provider protocol', async ({
  page,
}) => {
  await enter(page, true)
  const click = (name: string) => page.getByRole('button', { name, exact: true }).first().click()
  await click('共读与研究')
  await click('打开六页示例')
  await click('第 5 页')
  await expect(page.getByText(/外来流民因无本地户籍/).first()).toBeVisible()
  await page.getByLabel('个人批注').fill('Q7X 私注')
  await page.getByLabel('我的问题').fill('分母包含哪些人？')
  await click('保存私注')
  await click('请研究组考虑')
  await click('改用真实模型')
  for (const choose of [false, true]) {
    if (choose) await click('新建研究')
    const question = page.getByLabel('研究问题', { exact: true }).last()
    await question.fill('凭所给原文，九成指谁？')
    const checkbox = page.getByLabel('提交问题 · 第 5 页')
    await expect(checkbox).not.toBeChecked()
    if (choose) await checkbox.check()
    await page.getByLabel('本次调用上限').fill('1')
    await click('生成计划')
    await click('批准并开始')
    const result = choose ? /补核分母后只能确认/ : /仅核对了名册中的登记户数/
    await expect(page.getByText(result).first()).toBeVisible({ timeout: 30000 })
    await expect(page.getByText(/1 \/ 1 次调用/)).toBeVisible()
    if (choose) {
      await expect(page.getByText('按第五页限制了总体范围。')).toBeVisible()
      if (shotDir) await page.screenshot({ path: join(shotDir, 'desk-provider.png') })
    }
  }
})
test('live UI: reopen a legacy plan, approve, read and export native report', async ({ page }) => {
  test.setTimeout(320000)
  await enter(page, true)
  await page
    .locator('input[type=file]')
    .setInputFiles([
      { name: '甲县志.txt', mimeType: 'text/plain', buffer: Buffer.from('甲县志记载水灾在八月。') },
    ])
  await expect(page.getByText('已导入 1 份材料')).toBeVisible()
  // Seed the previous API in the fixture's empty test home. New UI launches use the desk.
  await page.evaluate(async () => {
    const api = async (path: string, data?: object) => {
      const response = await fetch('/api/v1' + path, {
        headers: {
          Authorization: 'Bearer ' + sessionStorage.getItem('pair'),
          'Content-Type': 'application/json',
        },
        method: data ? 'POST' : 'GET',
        body: data && JSON.stringify(data),
      })
      if (!response.ok) throw Error(path + ' ' + response.status)
      return response.json()
    }
    const workspaceId = (await api('/workspaces')).workspaces[0].id
    const sourceIds = [(await api('/workspaces/' + workspaceId + '/materials')).materials[0].id]
    for (const id of ['10032', '10033']) await api('/setup/sister', { id })
    await api('/research/runs', {
      requestId: crypto.randomUUID(),
      workspaceId,
      sourceIds,
      question: '水灾发生在几月？',
      maxDepth: 1,
      maxNodes: 1,
      maxCalls: 100,
      planApproval: true,
    })
  })
  await page.reload()
  await page
    .getByRole('button', { name: /水灾发生在几月/ })
    .first()
    .click()
  await expect(page.getByRole('button', { name: '同意并继续' })).toBeVisible({ timeout: 60000 })
  await page.getByRole('button', { name: /待处理\s*1/ }).click({ timeout: 10000 })
  await page.getByRole('dialog').getByRole('button', { name: '水灾发生在几月？' }).click()
  await page.getByRole('button', { name: '多窗', exact: true }).click()
  const split = page.getByRole('region', { name: '多窗对照' })
  await expect(split.getByRole('button', { name: '同意并继续' })).toBeVisible()
  await expect(split.getByText(/研究过程/)).toBeVisible()
  await page.getByLabel('研究分工').getByRole('button').first().click()
  await expect(split.locator('.node').first()).toHaveAttribute('aria-expanded', 'true')
  if (shotDir) await page.screenshot({ path: join(shotDir, 'research-split.png') })
  await page.getByRole('button', { name: '专注', exact: true }).click()
  if (shotDir) await page.screenshot({ path: join(shotDir, 'research-approval.png') })
  await page.getByRole('button', { name: '同意并继续' }).click()
  await expect(page.getByText(/八月/).last()).toBeVisible({ timeout: 220000 })
  if (shotDir) await page.screenshot({ path: join(shotDir, 'research-result.png') })
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出报告' }).click()
  expect((await download).suggestedFilename()).toContain('.md')
})
test('live UI: distinguish Chinese PDFs with the same filename, image preview and printed pages', async ({
  page,
}) => {
  test.setTimeout(150000)
  await enter(page)
  const file = (county: string) => ({
    name: '地方 志.pdf',
    mimeType: 'application/pdf',
    buffer: execFileSync(
      python,
      [
        '-c',
        'from tests.serve.test_reading import pdf; import sys; sys.stdout.buffer.write(pdf(sys.argv[1]))',
        county,
      ],
      { cwd: root },
    ),
  })
  await page.locator('input[type=file]').setInputFiles([file('甲县'), file('乙县')])
  await expect(page.getByText('已导入 2 份材料')).toBeVisible({ timeout: 80000 })
  await page
    .getByRole('button', { name: /材料库/ })
    .first()
    .click()
  for (const [county, index, n] of [
    ['甲县', 1, 12],
    ['乙县', 2, 17],
  ] as const) {
    await page.getByRole('button', { name: '预览 地方 志.pdf (' + index + ')' }).click()
    const preview = page.getByLabel('原文预览')
    const jump = preview.getByRole('spinbutton')
    await jump.fill(String(n))
    await jump.press('Enter')
    await expect(preview.getByText('印刷页码 ' + (100 + n))).toBeVisible()
    const sheet = preview.getByRole('img', { name: new RegExp('第 ' + n + ' 页$') })
    await expect
      .poll(() => sheet.evaluate((el) => (el as HTMLImageElement).naturalWidth))
      .toBeGreaterThan(100)
    await preview.getByRole('button', { name: '纯文本' }).click()
    await expect
      .poll(async () => (await preview.innerText()).replace(/\s/g, ''))
      .toContain(county + '水灾记载第' + n + '条')
    await page.keyboard.press('Escape')
  }
  await page.getByRole('button', { name: '完成' }).click()
})

test('tutorial recovers a private note, edits a pending plan and signs off a checked draft', async ({
  page,
}) => {
  test.setTimeout(125000)
  await enter(page)
  const click = (name: string) => page.getByRole('button', { name, exact: true }).first().click()
  await page
    .getByRole('button', { name: /互动教程/ })
    .last()
    .click()
  await click('第 5 页')
  await page.getByLabel('个人批注').fill('独有的私人猜想 U73')
  await page.getByLabel('我的问题').fill('统计分母指谁？')
  await expect
    .poll(() =>
      page.evaluate(async () => {
        const read = async (path: string) =>
          (
            await fetch('/api/v1' + path, {
              headers: { Authorization: 'Bearer ' + sessionStorage.getItem('pair') },
            })
          ).json()
        const wid = (await read('/workspaces')).workspaces[0].id
        return JSON.stringify(await read('/workspaces/' + wid + '/drafts'))
      }),
    )
    .toContain('统计分母指谁？')
  await page.reload()
  await expect(page.getByLabel('个人批注')).toHaveValue('独有的私人猜想 U73')
  await click('保存私注')
  await click('请研究组考虑')
  await page.getByLabel('提交问题 · 第 5 页').check()
  await click('生成计划')
  await click('修改计划')
  await page.locator('.desk-plan textarea').first().fill('为什么不能说全县九成？')
  await click('原文与共读')
  await click('新建研究')
  await expect(page.locator('.desk-plan textarea').first()).toHaveValue('为什么不能说全县九成？')
  await click('生成计划')
  await expect(page.getByText(/计划第 2 版/)).toBeVisible()
  await click('批准并开始')
  await click('材料 1 · 第 5 页')
  await click('关闭原文')
  await click('编辑正文')
  const editor = page.getByLabel('稿件正文')
  const body = (await editor.inputValue()) + '\n\n没有本地户籍的流民不在领粮名册中 [1:5]。'
  const saved = page.waitForResponse(
    (r) => r.url().endsWith('/drafts') && r.request().postData()?.includes('不在领粮名册中') === true,
  )
  await editor.fill(body)
  await saved
  await page.reload()
  await expect(editor).toHaveValue(body)
  await click('保存新版本')
  await click('核对这句')
  await expect(page.getByLabel('核对原句')).toHaveValue(/不入领粮名册/)
  await page.getByLabel('与本段的关系').selectOption('support')
  await page.getByLabel('核对理由').fill('第 5 页记载流民无户籍，不入名册。')
  await click('记入本次修改')
  await click('采用此版')
  await expect(page.getByText('已采用第 3 版')).toBeVisible()
  const down = page.waitForEvent('download')
  await click('导出 Word')
  const path = await (await down).path()
  const doc = execFileSync(
    python,
    [
      '-B',
      '-X',
      'utf8',
      '-c',
      "import sys,zipfile;print(zipfile.ZipFile(sys.argv[1]).read('word/document.xml').decode())",
      path,
    ],
    { encoding: 'utf8' },
  )
  expect(doc).toContain('没有本地户籍的流民')
  expect(doc).not.toContain('私人猜想 U73')
})

test('two selected works retain their own grants, page identities and the question on reorder', async ({
  page,
}) => {
  test.setTimeout(115000)
  await enter(page, true)
  const click = (name: string) => page.getByRole('button', { name, exact: true }).first().click()
  await page.getByLabel('研究问题').fill('比较这两份材料')
  await page
    .locator('input[type=file]')
    .setInputFiles(
      ['甲', '乙'].map((n) => ({
        name: '县志.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from(n + '地降水记录'),
      })),
    )
  await expect(page.getByText('已导入 2 份材料')).toBeVisible()
  await click('切换模式')
  await page.locator('.pop.modes button').filter({ hasText: '新建研究' }).click()
  await click('发送')
  const select = page.getByLabel('当前材料')
  const ids = await select
    .locator('option')
    .evaluateAll((nodes) => nodes.map((n) => (n as HTMLOptionElement).value))
  expect(ids.length).toBe(2)
  await select.selectOption(ids[1])
  await expect(page.locator('.desk-plan textarea').first()).toHaveValue('比较这两份材料')
  await page.getByLabel('本次调用上限').fill('1')
  const plan = page.waitForRequest((r) => r.url().endsWith('/desk') && r.method() === 'POST')
  await click('生成计划')
  expect((await plan).postDataJSON().materials.map((g: { sourceId: string }) => g.sourceId)).toEqual([
    ids[1],
    ids[0],
  ])
  await expect(page.getByText(/材料 2.*来源版/)).toBeVisible()
  await click('批准并开始')
  await expect(page.getByText(/有回执的原文选段涉及 2 页/)).toBeVisible({ timeout: 17000 })
  await expect(page.getByText('本稿仍待核对，暂不能采用。', { exact: false })).toBeVisible()
})

test('switching zh-CN, en, ja and back keeps the draft and does not touch the service', async ({
  page,
}) => {
  test.setTimeout(90000)
  await enter(page)
  await page.getByRole('button', { name: '新建项目' }).click()
  await page.getByLabel('项目名称').fill('三语草稿')
  await page.getByRole('button', { name: '创建项目' }).click()
  await expect(page.locator('.project-picker')).toContainText('三语草稿')
  const textbox = page.getByLabel('研究问题')
  const draft = '一段不应遗失的三语草稿'
  await textbox.fill(draft)
  await expect(page.getByRole('button', { name: '发送', exact: true })).toBeEnabled()
  const state = () =>
    page.evaluate(async () => {
      const read = async (path: string) =>
        (
          await fetch('/api/v1' + path, {
            headers: { Authorization: 'Bearer ' + sessionStorage.getItem('pair') },
          })
        ).json()
      const workspaces = await read('/workspaces')
      const workspaceId = workspaces.workspaces[0]?.id
      if (!workspaceId) throw Error('expected a workspace')
      const scoped = (path: string) => read(path + '?workspaceId=' + workspaceId)
      return JSON.stringify({
        workspaces,
        sessions: await scoped('/sessions'),
        materials: await read('/workspaces/' + workspaceId + '/materials'),
        runs: await scoped('/research/runs'),
        interactions: await scoped('/interactions'),
      })
    })
  expect(JSON.parse(await state()).workspaces.workspaces).toHaveLength(1)
  const before = await state()
  const writes: string[] = []
  page.on('request', (request) => {
    if (request.method() !== 'GET' && new URL(request.url()).pathname.startsWith('/api/v1/'))
      writes.push(request.method() + ' ' + new URL(request.url()).pathname)
  })
  const picker = page.getByLabel('语言 / Language / 言語')
  const locales = [
    ['en', /^Welcome to\s+Misaka-Agent$/, 'Research question', 'Send', 'Model settings'],
    ['ja', /^ようこそ\s+Misaka-Agent$/, '調査課題', '送信', 'モデル設定'],
    ['zh-CN', /^欢迎使用\s+Misaka-Agent$/, '研究问题', '发送', '模型设置'],
  ] as const
  for (const [locale, heading, label, send, settings] of locales) {
    await picker.selectOption(locale)
    await expect(page.getByRole('heading', { name: heading })).toBeVisible()
    await expect(page.getByLabel(label)).toHaveValue(draft)
    await expect(page.getByRole('button', { name: send, exact: true })).toBeEnabled()
    await expect(page.locator('html')).toHaveAttribute('lang', locale)
    await expect(page.getByRole('button', { name: settings, exact: true }).first()).toBeVisible()
    expect(await picker.inputValue()).toBe(locale)
  }
  expect(writes).toEqual([])
  expect(await state()).toBe(before)
})

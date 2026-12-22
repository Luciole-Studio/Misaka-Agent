import { expect, test, type Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { skillOperationIds } from '../packages/client/src/skills'

type Ready = {
  origin: string
  pairCode: string
  workspaceId: string
  workspaceName: string
  home: string
  profile: string
  skills: string
  bodies: Record<string, string>
}
type RecordedRequest = { method: string; path: string; body?: unknown; status?: number }

const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
const python =
  process.env.MISAKA_TEST_PYTHON ||
  join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

async function start(page: Page) {
  const child = spawn(python, ['-B', 'e2e/service.py', root, 'skills'], {
    env: {
      ...process.env,
      PYTHONDONTWRITEBYTECODE: '1',
      MISAKA_TELEMETRY: '0',
      MISAKA_OFFLINE: '1',
    },
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const pipe = createInterface(child.stdout)
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  const [line] = await Promise.race([
    once(pipe, 'line'),
    once(child, 'exit').then(([code]) => {
      throw Error('Skills test service stopped before pairing: ' + code)
    }),
  ])
  const ready = JSON.parse(String(line)) as Ready
  const requests: RecordedRequest[] = []
  const external: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.origin !== ready.origin) external.push(request.url())
    if (/\/skills(?:\/|$)/.test(url.pathname)) {
      requests.push({
        method: request.method(),
        path: url.pathname,
        body: request.postData() ? request.postDataJSON() : undefined,
      })
    }
  })
  page.on('response', (response) => {
    const url = new URL(response.url())
    const index = requests.findLastIndex(
      (request) => request.path === url.pathname && request.method === response.request().method(),
    )
    if (index >= 0) requests[index].status = response.status()
  })
  const api = async (method: string, path: string, data?: unknown) => {
    const token = await page.evaluate(() => sessionStorage.getItem('pair'))
    expect(token).toBeTruthy()
    const response = await page.request.fetch(ready.origin + '/api/v1' + path, {
      method,
      headers: { Origin: ready.origin, Authorization: 'Bearer ' + token },
      ...(data === undefined ? {} : { data }),
    })
    return { status: response.status(), body: await response.json() }
  }
  const stop = async () => {
    if (child.exitCode === null) {
      const closed = once(child, 'close')
      child.stdin.end('\n')
      await closed
    }
    pipe.close()
    expect(errors).toEqual([])
  }
  return { child, ready, requests, external, api, stop }
}

async function enter(page: Page, ready: Ready) {
  await page.goto(ready.origin)
  await page.getByLabel('配对码').fill(ready.pairCode)
  await page.getByRole('button', { name: '连接工作台' }).click()
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
  await page
    .getByRole('button', { name: /^插件市场/ })
    .first()
    .click()
  const panel = page.getByRole('dialog', { name: '插件市场' })
  await expect(panel).toBeVisible()
  await panel.getByRole('button', { name: '技能操作', exact: true }).click()
  await expect(panel.getByRole('heading', { name: '技能操作目录' })).toBeVisible()
  return panel
}

async function shot(page: Page, name: string) {
  if (!process.env.EVIDENCE_PATH) return
  await mkdir(process.env.EVIDENCE_PATH, { recursive: true })
  await page.screenshot({ path: join(process.env.EVIDENCE_PATH, name) })
}

async function saveEvidence(name: string, value: unknown) {
  if (!process.env.EVIDENCE_PATH) return
  await mkdir(process.env.EVIDENCE_PATH, { recursive: true })
  await writeFile(join(process.env.EVIDENCE_PATH, name), JSON.stringify(value, null, 2), 'utf8')
}

async function open(panel: ReturnType<Page['getByRole']>, id: string) {
  await panel.getByText(id, { exact: true }).click()
  await expect(panel.getByRole('button', { name: /返回操作目录/ })).toBeVisible()
  await expect(panel.locator('.market-heading code')).toHaveText(id)
}

async function back(panel: ReturnType<Page['getByRole']>) {
  await panel.getByRole('button', { name: /返回操作目录/ }).click()
  await expect(panel.getByRole('heading', { name: '技能操作目录' })).toBeVisible()
}

async function preview(panel: ReturnType<Page['getByRole']>) {
  await panel.getByRole('button', { name: '预览变更', exact: true }).click()
  await expect(panel.getByRole('button', { name: '确认执行', exact: true })).toBeVisible()
}

async function execute(panel: ReturnType<Page['getByRole']>) {
  await panel.getByRole('checkbox', { name: /我已核对/ }).check()
  await panel.getByRole('button', { name: '确认执行', exact: true }).click()
  await expect(panel.getByText(/回执 (completed|accepted)/)).toBeVisible()
}

async function read(panel: ReturnType<Page['getByRole']>) {
  await panel.getByRole('button', { name: '执行只读操作', exact: true }).click()
  await expect(panel.getByText(/回执 (completed|accepted)/)).toBeVisible()
}

test('real GUI exposes all 57 operations and keeps reads local and model-free', async ({ page }) => {
  test.setTimeout(120000)
  const service = await start(page)
  const { ready, api, requests, external, stop } = service
  try {
    const panel = await enter(page, ready)
    const setup = await api('GET', `/setup?workspaceId=${ready.workspaceId}`)
    expect(setup.body.preferences.localOnly).toBe(true)
    await expect(panel.getByText('57 项 · 54 支持 · 2 局部 · 1 受限')).toBeVisible()
    await expect(panel.locator('.skill-operation-card')).toHaveCount(57)
    for (const id of skillOperationIds) await expect(panel.getByText(id, { exact: true })).toBeVisible()

    await panel.getByLabel('按支持状态筛选').selectOption('restricted')
    await expect(panel.locator('.skill-operation-card')).toHaveCount(1)
    await expect(panel.getByText('hub-publish', { exact: true })).toBeVisible()
    await panel.getByLabel('按支持状态筛选').selectOption('')
    await expect(panel.locator('.skill-operation-card')).toHaveCount(57)

    const catalog = await api('GET', `/workspaces/${ready.workspaceId}/skills`)
    expect(catalog.status).toBe(200)
    expect(catalog.body.operations.map((row: { id: string }) => row.id).sort()).toEqual(
      [...skillOperationIds].sort(),
    )
    expect(catalog.body.scope).toMatchObject({ workspaceId: ready.workspaceId, role: 'last_order' })

    for (const id of skillOperationIds) {
      await open(panel, id)
      await back(panel)
    }

    await open(panel, 'list')
    const beforeRead = requests.length
    await read(panel)
    await expect(panel.getByText('demo', { exact: true })).toBeVisible()
    await expect(panel.getByText('second', { exact: true })).toBeVisible()
    await expect(panel.getByText('private-role', { exact: true })).toHaveCount(0)
    const readRequests = requests.slice(beforeRead)
    expect(readRequests.some((request) => request.path.endsWith('/preview'))).toBe(false)
    expect(readRequests.some((request) => request.path.endsWith('/execute'))).toBe(true)
    expect(readRequests.some((request) => /\/sessions|\/research/.test(request.path))).toBe(false)
    await expect(panel.getByText('无', { exact: true }).first()).toBeVisible()
    await shot(page, 'skills-catalog.png')

    await back(panel)
    await open(panel, 'hub-search')
    await panel.getByRole('textbox', { name: '检索词', exact: true }).fill('private interview')
    const online = panel.getByLabel(/主动在线搜索/)
    await expect(online).toBeDisabled()
    await expect(online).not.toBeChecked()
    const beforeSearch = requests.length
    await read(panel)
    const searchRequest = requests.slice(beforeSearch).find((request) => request.path.endsWith('/execute'))
    expect(searchRequest?.body).toMatchObject({
      operation: 'hub-search',
      arguments: { query: 'private interview', online: false },
    })
    const denied = await api('POST', `/workspaces/${ready.workspaceId}/skills/execute`, {
      requestId: crypto.randomUUID(),
      operation: 'hub-search',
      arguments: { query: 'private interview', online: true },
    })
    expect(denied.status).toBe(403)

    await back(panel)
    await open(panel, 'hub-publish')
    await expect(panel.getByRole('button', { name: '受限操作 · 不执行' })).toBeDisabled()
    expect(
      requests.some((request) => (request.body as { operation?: string })?.operation === 'hub-publish'),
    ).toBe(false)
    expect(external).toEqual([])
    expect(await readFile(join(ready.skills, 'demo', 'SKILL.md'), 'utf8')).toBe(ready.bodies.demo)
    await expect(panel.getByText('github-public', { exact: true })).toBeVisible()

    await saveEvidence('skills-catalog.json', {
      ready: { ...ready, pairCode: undefined },
      catalog: catalog.body,
      renderedOperationIds: skillOperationIds,
      requests,
      external,
      deniedOnlineSearch: denied,
    })
  } finally {
    await stop()
  }
})

test('real GUI confirms mutations, preserves idempotency, and persists version and recovery state', async ({
  page,
}) => {
  test.setTimeout(150000)
  const service = await start(page)
  const { ready, api, requests, stop } = service
  try {
    const panel = await enter(page, ready)
    await open(panel, 'pin')
    await panel.getByLabel('名称 / 标识').fill('demo')
    const previewRequest = page.waitForRequest(
      (request) => request.url().endsWith('/skills/preview') && request.method() === 'POST',
    )
    const previewResponse = page.waitForResponse(
      (response) => response.url().endsWith('/skills/preview') && response.request().method() === 'POST',
    )
    await preview(panel)
    const previewBody = (await previewRequest).postDataJSON()
    const previewReceipt = await (await previewResponse).json()
    await expect(panel).toContainText('"name": "demo"')
    await shot(page, 'skills-pin-preview.png')
    const executeRequest = page.waitForRequest(
      (request) => request.url().endsWith('/skills/execute') && request.method() === 'POST',
    )
    await execute(panel)
    const executeBody = (await executeRequest).postDataJSON()
    expect(previewBody).toMatchObject({ operation: 'pin', arguments: { name: 'demo' } })
    expect(executeBody).toMatchObject({
      operation: 'pin',
      arguments: { name: 'demo' },
      confirmation: previewReceipt.confirmation,
    })
    expect(executeBody.requestId).not.toBe(previewBody.requestId)

    const path = `/workspaces/${ready.workspaceId}/skills`
    const repeated = await api('POST', path + '/execute', executeBody)
    expect(repeated.status).toBe(200)
    expect(repeated.body.status).toBe('completed')
    const firstReceipt = repeated.body
    expect((await api('POST', path + '/execute', executeBody)).body).toEqual(firstReceipt)
    const conflict = await api('POST', path + '/execute', {
      ...executeBody,
      arguments: { name: 'second' },
    })
    expect(conflict.status).toBe(409)
    const reused = await api('POST', path + '/execute', {
      ...executeBody,
      requestId: crypto.randomUUID(),
    })
    expect(reused.status).toBe(409)
    const usage = JSON.parse(await readFile(join(ready.skills, '.usage.json'), 'utf8'))
    expect(usage.demo.pinned).toBe(true)

    await back(panel)
    await open(panel, 'archive')
    await panel.getByLabel('名称 / 标识').fill('second')
    await preview(panel)
    await execute(panel)
    await expect(readFile(join(ready.skills, 'second', 'SKILL.md'), 'utf8')).rejects.toThrow()
    expect(
      (await readdir(join(ready.skills, '.archive'), { recursive: true })).some((name) =>
        name.endsWith('SKILL.md'),
      ),
    ).toBe(true)

    await back(panel)
    await open(panel, 'restore')
    await panel.getByLabel('名称 / 标识').fill('second')
    await preview(panel)
    await execute(panel)
    expect(await readFile(join(ready.skills, 'second', 'SKILL.md'), 'utf8')).toBe(ready.bodies.second)

    await back(panel)
    await open(panel, 'backup')
    await panel.getByLabel('备份原因').fill('e2e-before-change')
    await preview(panel)
    await execute(panel)
    const backups = await readdir(join(ready.skills, '.curator_backups'), { withFileTypes: true })
    const backup = backups.find((entry) => entry.isDirectory() && entry.name !== '.rollback-staging-')
    expect(backup).toBeTruthy()
    await panel.getByRole('button', { name: '恢复此备份', exact: true }).click()
    await expect(panel.getByLabel('名称 / 标识')).toHaveValue(backup!.name)
    await writeFile(
      join(ready.skills, 'demo', 'SKILL.md'),
      ready.bodies.demo + '\nChanged after backup.\n',
      'utf8',
    )
    await preview(panel)
    await execute(panel)
    expect(await readFile(join(ready.skills, 'demo', 'SKILL.md'), 'utf8')).toBe(ready.bodies.demo)

    await back(panel)
    await open(panel, 'hub-snapshot-export')
    await read(panel)
    await panel.getByRole('button', { name: '载入导入表单' }).click()
    await expect(panel.getByLabel('快照 JSON')).toHaveValue(/"skills"/)
    await preview(panel)
    await execute(panel)

    const ledger = await api('POST', path + '/execute', {
      requestId: crypto.randomUUID(),
      operation: 'ledger',
      arguments: {},
    })
    expect(ledger.status).toBe(200)
    expect(ledger.body.result.entries.length).toBeGreaterThan(0)
    const persisted = {
      pinned: JSON.parse(await readFile(join(ready.skills, '.usage.json'), 'utf8')).demo.pinned,
      demo: await readFile(join(ready.skills, 'demo', 'SKILL.md'), 'utf8'),
      second: await readFile(join(ready.skills, 'second', 'SKILL.md'), 'utf8'),
      backup: backup!.name,
      ledgerEntries: ledger.body.result.entries.length,
    }
    expect(persisted).toMatchObject({ pinned: true, demo: ready.bodies.demo, second: ready.bodies.second })
    await saveEvidence('skills-mutations.json', {
      ready: { ...ready, pairCode: undefined },
      previewBody,
      previewReceipt,
      executeBody,
      repeated,
      conflict,
      reused,
      persisted,
      requests,
    })
  } finally {
    await stop()
  }
})

test('real GUI queries an unknown receipt without replaying execution', async ({ page }) => {
  test.setTimeout(90000)
  const service = await start(page)
  const { ready, stop } = service
  let executes = 0
  let lookups = 0
  let unknown: Record<string, unknown> = {}
  await page.route('**/api/v1/workspaces/*/skills/execute', async (route) => {
    const body = route.request().postDataJSON()
    if (route.request().method() === 'POST' && body.operation === 'pin') {
      executes++
      unknown = {
        requestId: body.requestId,
        operation: 'pin',
        status: 'unknown',
        error: 'synthetic dispatch interruption',
      }
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(unknown) })
      return
    }
    await route.continue()
  })
  await page.route('**/api/v1/workspaces/*/skills/receipts/*', async (route) => {
    lookups++
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(unknown) })
  })
  try {
    const panel = await enter(page, ready)
    await open(panel, 'pin')
    await panel.getByLabel('名称 / 标识').fill('demo')
    await preview(panel)
    await panel.getByRole('checkbox', { name: /我已核对/ }).check()
    await panel.getByRole('button', { name: '确认执行', exact: true }).click()
    await expect(panel.getByText(/操作结果未知，未自动重发/)).toBeVisible()
    await expect(panel.getByRole('button', { name: '查询原回执' })).toBeVisible()
    await panel.getByRole('button', { name: '查询原回执' }).click()
    await expect(panel.getByText(/回执仍为未知结果，未自动重发/)).toBeVisible()
    expect(executes).toBe(1)
    expect(lookups).toBe(1)
    await saveEvidence('skills-unknown.json', {
      ready: { ...ready, pairCode: undefined },
      unknown,
      executes,
      lookups,
    })
  } finally {
    await stop()
  }
})

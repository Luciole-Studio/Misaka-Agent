import { expect, test, type Page } from '@playwright/test'
import { spawn, execFileSync } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { resolve, join } from 'node:path'
import { mkdir, readFile, readdir, stat, writeFile } from 'node:fs/promises'

const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
const python =
  process.env.MISAKA_TEST_PYTHON ||
  join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const shotDir = process.env.EVIDENCE_PATH

type Fixture = {
  home: string
  root: string
  workspaceId: string
  sessionId: string
  databasePath: string
  sessionFile: string
  legacyFile: string
  privateMarker: string
}
type Ready = { origin: string; pairCode: string; managerToken: string; fixture: Fixture }

let stop: undefined | (() => Promise<void>)

async function enter(page: Page, mode: 'lcm' | 'lcm-unknown' = 'lcm'): Promise<Ready> {
  const proc = spawn(python, ['e2e/service.py', root, mode], {
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const pipe = createInterface(proc.stdout)
  const errors: string[] = []
  stop = async () => {
    if (proc.exitCode === null) {
      proc.stdin.end('\n')
      await once(proc, 'close')
    }
    pipe.close()
    expect(errors).toEqual([])
  }
  const [line] = await Promise.race([
    once(pipe, 'line'),
    once(proc, 'exit').then(([code]) => {
      throw Error('Service exited ' + code)
    }),
  ])
  const ready = JSON.parse(line) as Ready
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(ready.origin)
  await page.getByLabel('配对码').fill(ready.pairCode)
  await page.getByRole('button', { name: '连接工作台' }).click()
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
  return ready
}

test.afterEach(async () => {
  await stop?.()
  stop = undefined
})

async function openLcm(page: Page) {
  await page.getByRole('button', { name: '设置', exact: true }).first().click()
  await page.getByRole('button', { name: '模型设置', exact: true }).first().click()
  await page.getByRole('button', { name: '上下文与用量', exact: true }).click()
  await expect(page.locator('.lcm-center')).toBeVisible()
  await expect(page.getByRole('button', { name: /创建 LCM 备份/ })).toBeVisible()
}

async function selectOperation(page: Page, name: RegExp) {
  await page.getByRole('button', { name }).first().click()
}

async function preview(page: Page, operation: string) {
  const response = page.waitForResponse(
    (item) =>
      item.url().endsWith('/api/v1/lcm/preview') && item.request().postDataJSON()?.operation === operation,
  )
  await page.getByRole('button', { name: /预览变更|运行只读检查/ }).click()
  const result = await response
  expect(result.status()).toBe(200)
  return { request: await result.request().postDataJSON(), plan: await result.json() }
}

async function execute(page: Page, operation: string) {
  await page.getByLabel('我已核对目标、影响、备份与恢复方式').check()
  const response = page.waitForResponse(
    (item) =>
      item.url().endsWith('/api/v1/lcm/execute') && item.request().postDataJSON()?.operation === operation,
  )
  await page.getByRole('button', { name: '确认执行' }).click()
  const result = await response
  expect(result.status()).toBe(200)
  return { request: await result.request().postDataJSON(), receipt: await result.json() }
}

async function authHeaders(page: Page, ready: Ready, token?: string) {
  return {
    Authorization: 'Bearer ' + (token || (await page.evaluate(() => sessionStorage.getItem('pair')))),
    Origin: ready.origin,
  }
}

async function evidence(name: string, value: unknown) {
  if (!shotDir) return
  await mkdir(shotDir, { recursive: true })
  await writeFile(join(shotDir, name), JSON.stringify(value, null, 2), 'utf8')
}

async function sqliteIntegrity(path: string) {
  return execFileSync(
    python,
    [
      '-I',
      '-c',
      'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("PRAGMA integrity_check").fetchone()[0])',
      path,
    ],
    { encoding: 'utf8' },
  ).trim()
}

test('live UI: LCM catalog, confirmed changes, restore evidence, usage and privacy', async ({ page }) => {
  test.setTimeout(180000)
  const ready = await enter(page)
  const legacyBefore = await readFile(ready.fixture.legacyFile, 'utf8')
  const executions: string[] = []
  page.on('request', (request) => {
    if (request.url().endsWith('/api/v1/lcm/execute')) executions.push(request.url())
  })
  await openLcm(page)

  await selectOperation(page, /创建 LCM 备份/)
  await expect(page.getByText('已配对的桌面会话 · 逐次确认')).toBeVisible()
  await expect(page.getByText('每次变更都要预览并确认')).toBeVisible()
  await expect(page.getByText('不依赖会话')).toBeVisible()
  await expect(page.getByText('不调用模型')).toBeVisible()
  await expect(page.getByText('the backup is the artifact')).toBeVisible()
  await expect(page.getByText('stop LCM and restore the reported .sqlite3 file')).toBeVisible()
  const catalogText = await page.locator('.lcm-center').innerText()
  expect(catalogText).not.toContain(ready.fixture.home)
  expect(catalogText).not.toContain(ready.fixture.databasePath)
  expect(catalogText).not.toContain(ready.fixture.privateMarker)
  if (shotDir) await page.screenshot({ path: join(shotDir, 'lcm-catalog.png') })

  await selectOperation(page, /LCM 健康检查/)
  const doctor = await preview(page, 'lcm.doctor')
  expect(doctor.plan.readOnly).toBe(true)
  expect(doctor.plan.calls).toBe(0)
  expect(executions).toHaveLength(0)
  await expect(page.getByText('检查结果')).toBeVisible()

  await selectOperation(page, /创建 LCM 备份/)
  const backupPreview = await preview(page, 'lcm.backup')
  expect(backupPreview.plan.status).toBe('preview')
  expect(executions).toHaveLength(0)
  const backup = await execute(page, 'lcm.backup')
  expect(backup.request.requestId).toBe(backupPreview.request.requestId)
  expect(backup.request.confirmation).toBe(backupPreview.plan.confirmation)
  expect(backup.receipt.status).toBe('completed')
  expect(backup.receipt.backupPath).toBeTruthy()
  expect((await stat(backup.receipt.backupPath)).isFile()).toBe(true)
  expect(await sqliteIntegrity(backup.receipt.backupPath)).toBe('ok')
  await expect(page.getByText(/备份文件名：/)).toBeVisible()
  expect(await page.locator('.lcm-center').innerText()).not.toContain(backup.receipt.backupPath)

  const headers = await authHeaders(page, ready)
  const duplicate = await page.request.post(ready.origin + '/api/v1/lcm/execute', {
    headers,
    data: backup.request,
  })
  expect(duplicate.status()).toBe(200)
  expect(await duplicate.json()).toEqual(backup.receipt)
  const conflict = await page.request.post(ready.origin + '/api/v1/lcm/execute', {
    headers,
    data: { ...backup.request, parameters: { unexpected: true } },
  })
  expect(conflict.status()).toBe(409)

  const denied = await page.request.get(
    ready.origin + '/api/v1/lcm/operations?workspaceId=' + ready.fixture.workspaceId,
    { headers: await authHeaders(page, ready, ready.managerToken) },
  )
  expect(denied.status()).toBe(403)

  await selectOperation(page, /修复会话检查点摘要/)
  const repairPreview = await preview(page, 'lcm.repair')
  expect(repairPreview.plan.data.changed_files).toBe(1)
  const repair = await execute(page, 'lcm.repair')
  expect(repair.receipt.status).toBe('completed')
  expect(await readFile(ready.fixture.legacyFile, 'utf8')).not.toBe(legacyBefore)
  expect((await stat(repair.receipt.backupPath)).isDirectory()).toBe(true)
  expect((await readdir(repair.receipt.backupPath)).length).toBeGreaterThan(0)

  await page.getByLabel('LCM 会话').selectOption(ready.fixture.sessionId)
  await selectOperation(page, /轮转所选会话/)
  const rotatePreview = await preview(page, 'lcm.rotate')
  expect(rotatePreview.plan.data.fields.status).toBe('preview')
  const rotate = await execute(page, 'lcm.rotate')
  expect(rotate.receipt.status).toBe('completed')
  expect(rotate.receipt.data.fields.status).toBe('ok')
  expect(rotate.receipt.backupPath).toMatch(/rotate-latest\.sqlite3$/)
  expect((await stat(rotate.receipt.backupPath)).isFile()).toBe(true)
  expect(await sqliteIntegrity(rotate.receipt.backupPath)).toBe('ok')
  await expect(page.getByText(/备份文件名：.*rotate-latest\.sqlite3/)).toBeVisible()
  if (shotDir) await page.screenshot({ path: join(shotDir, 'lcm-rotate.png') })

  await page.getByRole('tab', { name: '用量与 trace' }).click()
  await page.getByRole('button', { name: '读取用量与 trace' }).click()
  await expect(page.getByLabel('LCM 用量指标')).toBeVisible()
  const metrics = await page.getByLabel('LCM 用量指标').innerText()
  expect(metrics).toMatch(/发送输入\s*14/)
  expect(metrics).toMatch(/缓存读取\s*6/)
  expect(metrics).toMatch(/缓存写入\s*2/)
  expect(metrics).toMatch(/缓存未命中\s*8/)
  expect(metrics).toMatch(/输出\s*6/)
  expect(metrics).toMatch(/推理\s*3/)
  expect(metrics).toMatch(/检索命中\s*2/)
  expect(metrics).toMatch(/检索未命中\s*1/)
  expect(metrics).toMatch(/引用\s*4/)
  expect(metrics).toMatch(/压缩来源\s*20/)
  expect(metrics).toMatch(/费用\s*未知/)
  await expect(page.locator('.lcm-table code').filter({ hasText: /^main$/ })).toBeVisible()
  await expect(page.locator('.lcm-table code').filter({ hasText: /^aux$/ })).toBeVisible()
  expect(await page.locator('.lcm-center').innerText()).not.toContain(ready.fixture.privateMarker)
  if (shotDir) await page.screenshot({ path: join(shotDir, 'lcm-usage.png') })

  const usageResponse = await page.request.get(
    ready.origin +
      '/api/v1/lcm/usage?workspaceId=' +
      ready.fixture.workspaceId +
      '&sessionId=' +
      ready.fixture.sessionId,
    { headers },
  )
  const traceResponse = await page.request.get(
    ready.origin +
      '/api/v1/lcm/trace?workspaceId=' +
      ready.fixture.workspaceId +
      '&sessionId=' +
      ready.fixture.sessionId,
    { headers },
  )
  expect(usageResponse.status()).toBe(200)
  expect(traceResponse.status()).toBe(200)
  const usage = await usageResponse.json()
  const trace = await traceResponse.json()

  await page.context().setOffline(true)
  await expect(page.getByText(/当前离线或正在重连/)).toBeVisible()
  await expect(page.getByRole('button', { name: '读取用量与 trace' })).toBeDisabled()
  await page.context().setOffline(false)

  await evidence('lcm-e2e.json', {
    fixture: ready.fixture,
    doctor,
    backupPreview,
    backup,
    duplicateStatus: duplicate.status(),
    conflictStatus: conflict.status(),
    managerDeniedStatus: denied.status(),
    repairPreview,
    repair,
    rotatePreview,
    rotate,
    usage,
    trace: {
      recording: trace.recording,
      usage: trace.usage,
      context_requests: trace.context_requests,
      operations: trace.operations,
    },
    offlineDisabled: true,
    executionRequests: executions.length,
  })
})

test('live UI: unknown LCM receipt is looked up without replay', async ({ page }) => {
  test.setTimeout(120000)
  const ready = await enter(page, 'lcm-unknown')
  await openLcm(page)
  await selectOperation(page, /创建 LCM 备份/)
  const previewResult = await preview(page, 'lcm.backup')
  let executions = 0
  page.on('request', (request) => {
    if (request.url().endsWith('/api/v1/lcm/execute')) executions += 1
  })
  await page.getByLabel('我已核对目标、影响、备份与恢复方式').check()
  const unknownResponse = page.waitForResponse((response) => response.url().endsWith('/api/v1/lcm/execute'))
  await page.getByRole('button', { name: '确认执行' }).click()
  const unknown = await unknownResponse
  expect(unknown.status()).toBe(200)
  expect((await unknown.json()).status).toBe('unknown')
  await expect(page.getByText(/结果未知，未自动重发/)).toBeVisible()
  await page.waitForTimeout(750)
  expect(executions).toBe(1)
  await expect(page.getByRole('button', { name: '预览变更' })).toBeDisabled()

  await page.getByRole('button', { name: '回查回执' }).click()
  await expect(page.getByText(/回执仍为未知，未自动重发/)).toBeVisible()
  expect(executions).toBe(1)
  const requestId = previewResult.request.requestId
  const headers = await authHeaders(page, ready)
  const receipt = await page.request.get(
    ready.origin + '/api/v1/lcm/receipts/' + requestId + '?workspaceId=' + ready.fixture.workspaceId,
    { headers },
  )
  expect(receipt.status()).toBe(200)
  expect((await receipt.json()).status).toBe('unknown')
  if (shotDir) await page.screenshot({ path: join(shotDir, 'lcm-unknown.png') })
  await evidence('lcm-unknown.json', {
    requestId,
    executeRequests: executions,
    receipt: await receipt.json(),
    autoReplayed: false,
  })
})

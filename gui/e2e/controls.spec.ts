import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { resolve, join } from 'node:path'
import { mkdir, readFile, writeFile } from 'node:fs/promises'

const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
const python =
  process.env.MISAKA_TEST_PYTHON ||
  join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const materialText = '甲县志记载水灾在八月。外来流民无本地户籍，不入领取名册。'

type WireRequest = { method: string; path: string; body?: unknown }
const cleanups: Array<() => Promise<void>> = []

test.afterEach(async () => {
  for (const cleanup of cleanups.splice(0)) await cleanup()
})

async function enter(page: Page, info: TestInfo) {
  const output = info.outputPath()
  await mkdir(output, { recursive: true })
  const modelLog = join(output, 'model-requests.jsonl')
  const proc = spawn(python, ['e2e/service.py', root, 'controls'], {
    cwd: process.cwd(),
    env: { ...process.env, MISAKA_TEST_MODEL_LOG: modelLog },
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const pipe = createInterface(proc.stdout)
  const errors: string[] = []
  const requests: WireRequest[] = []
  const observations: Record<string, unknown> = {}
  let pairCode = ''
  let origin = ''
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    if (request.method() !== 'POST' || !request.url().includes('/api/v1/')) return
    let body: unknown
    try {
      body = request.postDataJSON()
    } catch {
      body = request.postData()
    }
    requests.push({ method: request.method(), path: new URL(request.url()).pathname, body })
  })
  const stop = async () => {
    if (proc.exitCode === null) {
      proc.stdin.end('\n')
      await once(proc, 'close')
    }
    pipe.close()
    await writeFile(
      join(output, 'evidence.json'),
      JSON.stringify({ origin, requests, observations, errors, modelLog }, null, 2),
    )
    expect(errors).toEqual([])
  }
  cleanups.push(stop)
  const [line] = await Promise.race([
    once(pipe, 'line'),
    once(proc, 'exit').then(([code]) => {
      throw Error('Service exited ' + code)
    }),
  ])
  ;({ origin, pairCode } = JSON.parse(line))
  await page.goto(origin)
  await page.getByLabel('配对码').fill(pairCode)
  await page.getByRole('button', { name: '连接工作台' }).click()
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
  return { origin, modelLog, requests, observations, stop }
}

async function api(page: Page, path: string, data?: unknown): Promise<any> {
  return page.evaluate(
    async ({ path, data }) => {
      const response = await fetch('/api/v1' + path, {
        headers: {
          Authorization: 'Bearer ' + sessionStorage.getItem('pair'),
          'Content-Type': 'application/json',
        },
        method: data ? 'POST' : 'GET',
        body: data == null ? undefined : JSON.stringify(data),
      })
      const body = await response.json()
      if (!response.ok) throw Error(path + ' ' + response.status + ' ' + JSON.stringify(body))
      return body
    },
    { path, data },
  )
}

async function uploadText(page: Page, workspaceId: string, name: string, text: string): Promise<any> {
  return page.evaluate(
    async ({ workspaceId, name, text }) => {
      const response = await fetch(
        '/api/v1/workspaces/' + workspaceId + '/materials?name=' + encodeURIComponent(name),
        {
          headers: {
            Authorization: 'Bearer ' + sessionStorage.getItem('pair'),
            'Content-Type': 'application/octet-stream',
          },
          method: 'POST',
          body: text,
        },
      )
      const body = await response.json()
      if (!response.ok) throw Error('upload ' + response.status + ' ' + JSON.stringify(body))
      return body
    },
    { workspaceId, name, text },
  )
}

async function status(page: Page, path: string, data?: unknown) {
  return page.evaluate(
    async ({ path, data }) => {
      const response = await fetch('/api/v1' + path, {
        headers: {
          Authorization: 'Bearer ' + sessionStorage.getItem('pair'),
          'Content-Type': 'application/json',
        },
        method: data ? 'POST' : 'GET',
        body: data == null ? undefined : JSON.stringify(data),
      })
      return { status: response.status, body: await response.json() }
    },
    { path, data },
  )
}

async function reloadReady(page: Page) {
  const actions = page.waitForResponse(
    (r) => r.url().includes('/api/v1/actions?') && r.request().method() === 'GET',
  )
  const setup = page.waitForResponse(
    (r) => r.url().includes('/api/v1/setup') && r.request().method() === 'GET',
  )
  await page.reload()
  await Promise.all([actions, setup])
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
}

async function setupWorkspace(page: Page, generation = false) {
  const result = await page.evaluate(
    async ({ generation }) => {
      const call = async (path: string, data?: unknown) => {
        const response = await fetch('/api/v1' + path, {
          headers: {
            Authorization: 'Bearer ' + sessionStorage.getItem('pair'),
            'Content-Type': 'application/json',
          },
          method: data ? 'POST' : 'GET',
          body: data == null ? undefined : JSON.stringify(data),
        })
        const body = await response.json()
        if (!response.ok) throw Error(path + ' ' + response.status + ' ' + JSON.stringify(body))
        return body
      }
      const listing = await call('/workspaces')
      const workspace = listing.workspaces[0] || (await call('/workspaces', { name: '0.7 验收项目' }))
      for (const id of ['10031', '10032', '10033']) await call('/setup/sister', { id })
      const setup = await call('/setup?workspaceId=' + encodeURIComponent(workspace.id))
      const project = setup.preferenceScopes.project
      const values = {
        ...project.values,
        roles: { ...project.values.roles, '10031': 'local-fixture/local-model' },
        generationSettings: generation ? { contextWindow: 4096, maxOutput: 900 } : {},
        rolesGeneration: generation ? { '10031': { contextWindow: 8192, maxOutput: 1000 } } : {},
      }
      await call('/setup/preferences', {
        scope: 'project',
        workspaceId: workspace.id,
        revision: project.revision,
        values,
      })
      return { workspaceId: workspace.id as string }
    },
    { generation },
  )
  await page.evaluate(
    (workspaceId) => localStorage.setItem('misaka:workspace', workspaceId),
    result.workspaceId,
  )
  await reloadReady(page)
  return result
}

async function importMaterial(page: Page) {
  await page.locator('input[type=file]').setInputFiles({
    name: '合成县志.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(materialText),
  })
  await expect(page.getByText('已导入 1 份材料')).toBeVisible({ timeout: 15000 })
  const workspaceId = await page.evaluate(() => localStorage.getItem('misaka:workspace'))
  const sources = await api(page, '/workspaces/' + workspaceId + '/materials')
  return { workspaceId: workspaceId!, sourceId: sources.materials[0].id as string }
}

async function command(page: Page, value: string) {
  const composer = page.getByLabel('研究问题')
  await composer.fill(value)
  await expect(page.locator('.action-entry').first()).toBeVisible()
  await composer.press('Enter')
}

async function actionCard(page: Page, title: string, commandText: string) {
  await command(page, commandText)
  const dialog = page.getByRole('dialog', { name: title })
  await expect(dialog).toBeVisible()
  return dialog
}

async function previewAndConfirmAction(page: Page) {
  await page.getByRole('button', { name: '预览动作' }).click()
  await expect(page.getByRole('button', { name: '确认执行' })).toBeVisible()
  await page.getByRole('button', { name: '确认执行' }).click()
}

async function home(page: Page, workspaceId: string) {
  await page.evaluate((workspaceId) => {
    localStorage.setItem('misaka:workspace', workspaceId)
    localStorage.setItem('misaka:view', JSON.stringify({ kind: 'home', id: '' }))
  }, workspaceId)
  await reloadReady(page)
  await expect(page.getByLabel('研究问题')).toBeVisible()
}

async function modelRequests(path: string): Promise<any[]> {
  try {
    const text = await readFile(path, 'utf8')
    if (!text) return []
    const complete = text.endsWith('\n') ? text.slice(0, -1) : text.slice(0, text.lastIndexOf('\n') + 1)
    if (!complete) return []
    return complete
      .split('\n')
      .filter((line) => line.trim())
      .map((line) => JSON.parse(line))
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return []
    throw error
  }
}

async function createTeamTask(
  page: Page,
  title: string,
  options: { model?: string; contextWindow?: number; maxOutput?: number } = {},
) {
  const dialog = await actionCard(page, '成员与协作', '/create')
  await dialog.getByLabel('成员').fill('10031')
  await dialog.getByLabel('标题').fill(title)
  await dialog.getByLabel('正文').fill('只核对合成材料中的户籍边界。')
  if (options.model) await dialog.getByLabel('模型').fill(options.model)
  if (options.contextWindow)
    await dialog.getByLabel('生成设置 上下文窗口').fill(String(options.contextWindow))
  if (options.maxOutput) await dialog.getByLabel('生成设置 最大输出').fill(String(options.maxOutput))
  if (!options.model) expect(await dialog.getByLabel('模型').inputValue()).toBe('')
  await previewAndConfirmAction(page)
  const board = page.getByRole('dialog', { name: '成员与任务' })
  await expect(board).toBeVisible()
  if (!options.model)
    expect(await board.getByLabel('成员模型').inputValue()).toBe('local-fixture/local-model')
  await board.getByRole('button', { name: '保存任务卡' }).click()
  const card = board.locator('article').filter({ hasText: title })
  await expect(card).toBeVisible()
  return card
}

async function assignTeamTask(page: Page, card: ReturnType<Page['locator']>) {
  const response = page.waitForResponse(
    (r) =>
      r.url().endsWith('/team') &&
      r.request().method() === 'POST' &&
      r.request().postDataJSON()?.action === 'preview',
  )
  await card.getByRole('button', { name: '核对任务并指派' }).click()
  const preview = await (await response).json()
  await page.getByRole('button', { name: '确认投递一次' }).click()
  return preview
}

test('goal manager keeps history across reconnect, edit and clear with zero model calls', async ({
  page,
}, info) => {
  const service = await enter(page, info)
  const { workspaceId } = await setupWorkspace(page)
  const source = await uploadText(page, workspaceId, '合成县志.txt', materialText)
  expect(source.sourceVersion).toBeTruthy()
  await reloadReady(page)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const objective = '核对八月水灾和赈粮记录'
  const revised = '核对八月水灾的档案来源'
  const manager = page.getByRole('dialog', { name: '持续目标' })
  const composer = page.getByLabel('研究问题', { exact: true })
  await composer.fill('/goal ' + objective)
  await composer.press('Enter')
  await expect(manager.getByLabel('目标内容')).toHaveValue(objective)
  await manager.getByLabel('验收标准（每行一条）').fill('标记原文页码')
  await button('创建目标').click()
  await expect(manager.getByRole('heading', { name: objective })).toBeVisible()
  await button('确认授权').click()
  await manager.getByLabel('授权材料 合成县志.txt').check()
  await expect(button('提交授权')).toBeEnabled()
  await expect(manager.getByText(source.sourceVersion, { exact: false }).first()).toBeVisible()
  await button('取消').click()
  const writes = () => service.requests.filter((r) => r.path.startsWith('/api/v1/goals'))
  expect(writes()).toHaveLength(1)
  await reloadReady(page)
  await button('持续目标').click()
  await expect(manager.getByRole('heading', { name: objective })).toBeVisible()
  await button('刷新状态').click()
  expect(writes()).toHaveLength(1)
  await button('编辑目标').click()
  await manager.getByLabel('目标内容').fill(revised)
  await button('保存修改').click()
  await expect(manager.getByRole('heading', { name: revised })).toBeVisible()
  await button('清除绑定').click()
  await button('确认执行').click()
  await expect(manager.getByText('当前绑定', { exact: false })).toHaveCount(0)
  const state = await api(page, '/goals?workspaceId=' + encodeURIComponent(workspaceId))
  expect(state.currentId).toBeNull()
  expect(state.goals).toHaveLength(1)
  expect(state.goals[0]).toMatchObject({
    objective: revised,
    bound: false,
    status: 'waiting_decision',
    authorizationActive: false,
  })
  expect(state.goals[0].history.some((item: { objective: string }) => item.objective === objective)).toBe(
    true,
  )
  await page.keyboard.press('Escape')
  for (const [language, title, create] of [
    ['en', 'Ongoing goals', 'New goal'],
    ['ja', '継続目標', '新しい目標'],
    ['zh-CN', '持续目标', '新建目标'],
  ]) {
    await page.getByLabel('语言 / Language / 言語').selectOption(language)
    await button(title).click()
    const localized = page.getByRole('dialog', { name: title })
    await expect(localized.getByRole('button', { name: create })).toBeVisible()
    await expect(localized.getByRole('button', { name: new RegExp(revised) })).toBeVisible()
    await page.keyboard.press('Escape')
  }
  expect(writes()).toHaveLength(3)
  expect(await modelRequests(service.modelLog)).toHaveLength(0)
})

test('goal manager retains the draft without accepting an out-of-range citation after one call', async ({
  page,
}, info) => {
  const service = await enter(page, info)
  const { workspaceId } = await setupWorkspace(page)
  const source = await uploadText(page, workspaceId, '合成县志.txt', materialText)
  await reloadReady(page)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const manager = page.getByRole('dialog', { name: '持续目标' })
  const objective = '核对水灾发生月份'
  await button('持续目标').click()
  await button('新建目标').click()
  await manager.getByLabel('目标内容').fill(objective)
  await expect(manager.getByLabel('验收标准（每行一条）')).toHaveAttribute('placeholder', '可以留空')
  await manager.getByLabel('预算上限').fill('2')
  await manager.getByLabel('收尾预留').fill('1')
  await button('创建目标').click()
  await expect(manager.getByRole('heading', { name: objective })).toBeVisible()
  const draft = (await api(page, '/goals?workspaceId=' + encodeURIComponent(workspaceId))).goals[0]
  expect(draft).toMatchObject({ acceptance: [], authorizationActive: false, budgetSpent: 0 })
  expect(await modelRequests(service.modelLog)).toHaveLength(0)
  await button('确认授权').click()
  await manager.getByLabel('授权材料 合成县志.txt').check()
  await expect(manager.getByLabel('允许使用收尾预留')).toBeChecked()
  await expect(manager.getByText(/local-fixture\/local-model/).first()).toBeVisible()
  await button('提交授权').click()
  const current = async () =>
    (await api(page, '/goals?workspaceId=' + encodeURIComponent(workspaceId))).goals[0]
  // The loopback fixture cites [1:2] but only the single uploaded page is authorized.
  await expect.poll(async () => (await current()).status, { timeout: 15000 }).toBe('bounded_closeout')
  const goal = await current()
  expect(goal.runIds).toHaveLength(1)
  expect(goal).toMatchObject({
    blocker: null,
    verifiedAnswers: [],
    budgetSpent: 1,
    budgetCap: 2,
    closeoutReserve: 1,
    budgetRemaining: 1,
    authScope: {
      allowCloseout: true,
      materials: [
        { sourceId: source.id, sourceVersion: source.sourceVersion, ranges: [{ first: 1, last: 1 }] },
      ],
      models: ['local-fixture/local-model'],
      tools: ['read'],
      mode: 'standard',
    },
  })
  await button('刷新状态').click()
  await button(goal.runIds[0]).click()
  await expect(page.getByRole('heading', { name: new RegExp(objective) })).toBeVisible()
  const draftRun = (await api(page, '/workspaces/' + workspaceId + '/desk')).runs[0]
  expect(draftRun.id).toBe(goal.runIds[0])
  expect(draftRun.versions[0].body).toContain('[1:2]')
  expect(draftRun.versions[0].sources).toEqual([])
  await expect(page.getByLabel('本版待核对')).toContainText('引文 [1:2] 未获准或不可定位。')
  await expect(button('采用此版')).toBeEnabled()
  expect((await modelRequests(service.modelLog)).length).toBe(1)
  expect(service.requests.filter((r) => r.path.endsWith('/desk') && r.method === 'POST')).toHaveLength(0)
  service.observations.goal = {
    status: goal.status,
    blocker: goal.blocker,
    runIds: goal.runIds,
    budgetSpent: goal.budgetSpent,
    closeoutReserve: goal.closeoutReserve,
  }
})

test('goal verification checks each requirement against an explicitly reviewed edition without adoption', async ({ page }, info) => {
  await verifyEdition(page, info, true)
})

test('goal with no custom checks closes with a draft and still allows voluntary verification', async ({ page }, info) => {
  await verifyEdition(page, info, false)
})

async function verifyEdition(page: Page, info: TestInfo, withChecks: boolean) {
  test.setTimeout(90000)
  const service = await enter(page, info)
  const { workspaceId } = await setupWorkspace(page)
  const path = '/workspaces/' + workspaceId
  const state = await api(page, path + '/desk')
  const sample = await api(page, path + '/desk', {
    action: 'sample',
    requestId: crypto.randomUUID(),
    revision: state.revision,
  })
  const source = (await api(page, path + '/materials')).materials.find(
    (s: { id: string }) => s.id === sample.sampleId,
  )
  const goal = await api(page, '/goals', {
    workspaceId,
    requestId: crypto.randomUUID(),
    objective: '核对名册登记范围',
    ...(withChecks ? { acceptance: ['限定范围'], requiredAnswers: ['登记对象'] } : {}),
  })
  const goalPath = '/goals/' + goal.id
  await api(page, goalPath + '/commands', {
    action: 'confirm',
    requestId: crypto.randomUUID(),
    expectedVersion: goal.version,
    expectedAuthVersion: goal.authVersion,
    budgetCap: 4,
    closeoutReserve: 1,
    authScope: {
      allowSupplement: true,
      tools: ['read'],
      models: ['local-fixture/local-model'],
      mode: 'standard',
      materials: [
        { sourceId: source.id, sourceVersion: source.sourceVersion, ranges: [{ first: 1, last: 4 }] },
      ],
    },
  })
  await expect.poll(() => api(page, goalPath), { timeout: 15000 }).toMatchObject({
    status: withChecks ? 'waiting_decision' : 'bounded_closeout',
    blocker: withChecks ? 'awaiting_verification' : null,
    budgetSpent: 1,
    budgetRemaining: 3,
    verifiedAnswers: [],
  })
  const rid = (await api(page, goalPath)).runIds[0]
  await reloadReady(page)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await button('持续目标').click()
  if (withChecks) await expect(page.getByText(/等待作者核验/)).toBeVisible()
  else {
    await expect(page.getByLabel('目标详情').getByText(/^有据收束 · /)).toBeVisible()
    await expect(page.getByText(/等待作者核验/)).toHaveCount(0)
  }
  await button(rid).click()
  await button('核对这句').first().click()
  await page.getByLabel('核对原句').fill('在册一百户')
  await page.getByLabel('与本段的关系').selectOption('support')
  await page.getByLabel('核对理由').fill('第二页原文限定在册户数。')
  await button('记入本次修改').click()
  await expect.poll(async () => (await api(page, path + '/desk')).runs[0].status).toBe('done')
  await button('打开关联目标').click()
  const manager = page.getByRole('dialog', { name: '持续目标' })
  const items = withChecks ? ['限定范围', '登记对象'] : ['稿件']
  for (const item of items) {
    await button('核验目标').click()
    await expect(manager.getByText(/最新稿件版本/).first()).toBeVisible()
    if (withChecks) await manager.getByRole('radio', { name: new RegExp(item) }).check()
    else await expect(manager.getByText('未设置分项要求，请核对整份稿件。')).toBeVisible()
    await manager.getByLabel('核验理由（必填）').fill(item + '：第 2 页仅记载在册户数。')
    await button('提交核验').click()
    await expect(manager.getByRole('status')).toContainText(item === '限定范围' ? '待确认' : '已达成')
  }
  const done = await api(page, goalPath)
  expect(done).toMatchObject({
    status: 'achieved',
    budgetSpent: 1,
    verifiedAnswers: items.map((id) => ({ id, artifactId: rid + ':v2' })),
  })
  expect((await api(page, path + '/desk')).runs[0].adopted).toBeNull()
  expect(await modelRequests(service.modelLog)).toHaveLength(1)
  service.observations.verification = {
    status: done.status,
    verifiedAnswers: done.verifiedAnswers,
    budgetSpent: done.budgetSpent,
  }
}

test('Desk native scheduler previews policy and opens the same approved study', async ({ page }, info) => {
  test.setTimeout(100000)
  const service = await enter(page, info)
  const { workspaceId } = await setupWorkspace(page)
  await uploadText(page, workspaceId, '合成县志.txt', materialText)
  await reloadReady(page)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await button('共读与研究').first().click()
  await button('新建研究').last().click()
  await page.getByLabel('研究问题', { exact: true }).last().fill('合成县志记载水灾发生在几月？')
  await page.getByLabel('调度引擎').selectOption('native')
  await expect(page.getByLabel('审批策略')).toHaveValue('manual')
  await button('勾选全部已配置协作者').click()
  await page.getByLabel('本次调用上限').fill('12')
  await button('生成计划').click()
  await expect(button('批准并开始')).toBeVisible()
  const path = '/workspaces/' + workspaceId + '/desk'
  const planned = (await api(page, path)).runs[0]
  expect(planned).toMatchObject({ driver: 'native', planApproval: true, status: 'planned' })
  expect(await modelRequests(service.modelLog)).toHaveLength(0)
  await button('批准并开始').click()
  await expect(button('同意并继续')).toBeVisible({ timeout: 60000 })
  const admitted = (await api(page, path)).runs[0]
  expect(admitted.nativeRunId).toBe(planned.id)
  const study = await api(page, '/research/runs/' + encodeURIComponent(planned.id))
  expect(study).toMatchObject({
    id: planned.id,
    limits: { planApproval: true },
    waitingReason: 'plan_approval',
  })
  await expect(page.getByText('等待计划批准', { exact: true })).toBeVisible()
  await button('后退').click()
  await button('撤回授权').click()
  await button('确认撤回').click()
  await expect.poll(async () => (await api(page, path)).runs[0].status).toBe('revoked')
  service.observations.native = {
    id: planned.id,
    driver: admitted.driver,
    waitingReason: study.waitingReason,
  }
})

test('live 0.7 controls: team binds explicit models and preserves project defaults', async ({
  page,
}, info) => {
  test.setTimeout(180000)
  const service = await enter(page, info)
  const { workspaceId } = await setupWorkspace(page, true)

  const defaultCard = await createTeamTask(page, '沿用成员偏好')
  const defaultPreview = await assignTeamTask(page, defaultCard)
  expect(defaultPreview.model).toBe('local-fixture/local-model')
  expect(defaultPreview.config).toMatchObject({ contextWindow: 8192, maxOutput: 1000 })
  await expect.poll(async () => (await modelRequests(service.modelLog)).length).toBe(1)
  await page.getByRole('dialog', { name: '成员与任务' }).getByRole('button', { name: '关闭' }).click()

  const explicitCard = await createTeamTask(page, '绑定指定模型', {
    model: 'local-fixture/local-alternate',
    contextWindow: 8192,
    maxOutput: 1200,
  })
  const explicitPreview = await assignTeamTask(page, explicitCard)
  expect(explicitPreview.model).toBe('local-fixture/local-alternate')
  expect(explicitPreview.config).toMatchObject({ contextWindow: 8192, maxOutput: 1200 })
  await expect.poll(async () => (await modelRequests(service.modelLog)).length).toBe(2)

  const requests = await modelRequests(service.modelLog)
  expect(requests[0].body).toMatchObject({ model: 'local-model', max_tokens: 1000 })
  expect(requests[1].body).toMatchObject({ model: 'local-alternate', max_tokens: 1200 })
  const snapshot = await api(page, '/workspaces/' + workspaceId + '/team')
  expect(snapshot.tasks.map((task: any) => task.model)).toEqual([
    'local-fixture/local-alternate',
    'local-fixture/local-model',
  ])
  const before = requests.length
  const rejected = await status(page, '/workspaces/' + workspaceId + '/team', {
    action: 'preview',
    requestId: crypto.randomUUID(),
    member: '10031',
    text: '不能悄悄换模型',
    model: 'local-fixture/missing',
  })
  expect(rejected.status).toBe(409)
  expect((await modelRequests(service.modelLog)).length).toBe(before)
  service.observations.team = {
    defaultPreview,
    explicitPreview,
    persistedTasks: snapshot.tasks,
    rejectedModelStatus: rejected.status,
    wire: requests.map((request) => {
      const body = request.body as { model?: string; max_tokens?: number }
      return { model: body.model, maxTokens: body.max_tokens }
    }),
  }
  await page.screenshot({ path: join(info.outputPath(), 'team.png'), fullPage: true })
})

test('live 0.7 controls: research graph applies standard mode and Japanese output prompts', async ({
  page,
}, info) => {
  test.setTimeout(240000)
  const service = await enter(page, info)
  const { workspaceId } = await setupWorkspace(page)
  const { sourceId } = await importMaterial(page)

  const dialog = await actionCard(page, '多分支研究与并行复核', '/research graph')
  await dialog.getByLabel('问题').fill('合成县志记载水灾发生在几月？')
  await dialog.getByLabel('材料编号').fill(sourceId)
  await dialog.getByLabel('调用上限').fill('12')
  await dialog.getByLabel('mode').selectOption('standard')
  await dialog.getByLabel('输出语言').selectOption('ja')
  await previewAndConfirmAction(page)

  const graph = page.getByRole('dialog', { name: '多分支研究与并行复核' })
  await expect(graph.getByRole('button', { name: '预览实际摘录' })).toBeVisible()
  const previewResponse = page.waitForResponse(
    (r) => r.url().endsWith('/research/runs/preview') && r.request().method() === 'POST',
  )
  await graph.getByRole('button', { name: '预览实际摘录' }).click()
  const preview = await (await previewResponse).json()
  expect(preview.limits).toMatchObject({
    mode: 'standard',
    max_depth: 0,
    max_nodes: 1,
    output_language: 'ja',
  })

  const launchResponse = page.waitForResponse(
    (r) => r.url().endsWith('/research/runs') && r.request().method() === 'POST',
  )
  await graph.getByRole('button', { name: '确认发起研究' }).click()
  const launched = await (await launchResponse).json()
  expect(launched.id).toBeTruthy()
  await expect(page.getByRole('button', { name: '同意并继续' })).toBeVisible({ timeout: 60000 })
  await expect.poll(async () => (await modelRequests(service.modelLog)).length).toBeGreaterThanOrEqual(1)
  const planning = (await modelRequests(service.modelLog)).find((request) =>
    JSON.stringify(request.body).includes('misaka_research_assign'),
  )
  expect(JSON.stringify(planning.body)).toContain('# Standard research')
  expect(JSON.stringify(planning.body)).toContain('Japanese')

  await page.getByRole('button', { name: '同意并继续' }).click()
  await expect
    .poll(
      async () =>
        (await modelRequests(service.modelLog)).some((request) =>
          JSON.stringify(request.body).includes('misaka_card_complete'),
        ),
      { timeout: 120000 },
    )
    .toBe(true)
  const roleRequest = (await modelRequests(service.modelLog)).find((request) =>
    JSON.stringify(request.body).includes('misaka_card_complete'),
  )
  expect(JSON.stringify(roleRequest.body)).toContain('Japanese')

  const standardExpanded = await status(page, '/research/runs/preview', {
    workspaceId,
    question: '标准范围',
    requestId: crypto.randomUUID(),
    sourceIds: [sourceId],
    maxCalls: 2,
    mode: 'standard',
    maxNodes: 2,
  })
  expect(standardExpanded.status).toBe(400)
  const legacy = await status(page, '/research/runs/preview', {
    workspaceId,
    question: '旧默认行为',
    requestId: crypto.randomUUID(),
    sourceIds: [sourceId],
    maxCalls: 2,
    maxDepth: 2,
    maxNodes: 4,
    parallel: 2,
    sisterParallel: 3,
  })
  expect(legacy.status).toBe(200)
  expect(legacy.body.limits).toMatchObject({ mode: 'deep', max_depth: 2, max_nodes: 4 })
  expect(legacy.body.limits).not.toHaveProperty('output_language')
  const runState = await api(page, '/research/runs/' + launched.id)
  service.observations.research = {
    preview,
    planningPrompt: {
      standard: JSON.stringify(planning.body).includes('# Standard research'),
      japanese: JSON.stringify(planning.body).includes('Japanese'),
    },
    rolePrompt: { japanese: JSON.stringify(roleRequest.body).includes('Japanese') },
    runState: {
      id: runState.id,
      status: runState.status,
      limits: runState.limits,
      budget: runState.budget,
    },
    standardExpandedStatus: standardExpanded.status,
    legacyPreview: legacy.body,
  }
  await page.screenshot({ path: join(info.outputPath(), 'research.png'), fullPage: true })
})

test('live 0.7 controls: reading forwards identity, node, focus, lenses and using', async ({
  page,
}, info) => {
  test.setTimeout(180000)
  const service = await enter(page, info)
  const { workspaceId } = await setupWorkspace(page)
  const { sourceId } = await importMaterial(page)
  const graphPath = '/workspaces/' + workspaceId + '/reading-graph'
  const opened = await api(page, graphPath, {
    action: 'open',
    requestId: crypto.randomUUID(),
    question: '哪些人不在名册？',
    materials: [{ sourceId, ranges: [{ first: 1, last: 1 }] }],
    limit: 12,
  })
  const initialRequestId = crypto.randomUUID()
  const initialPreview = await api(page, graphPath, {
    action: 'preview',
    requestId: initialRequestId,
    readingId: opened.id,
    revision: 0,
    model: 'local-fixture/local-model',
    operation: { method: 'overview', nodeId: 'N0' },
  })
  await api(page, graphPath, {
    action: 'execute',
    requestId: initialRequestId,
    readingId: opened.id,
    revision: 0,
    model: 'local-fixture/local-model',
    operation: { method: 'overview', nodeId: 'N0' },
    approval: initialPreview.approval,
  })
  await expect.poll(async () => (await api(page, graphPath + '?readingId=' + opened.id)).busy).toBe(false)

  await home(page, workspaceId)
  let dialog = await actionCard(page, '梳理论证', '/read reconstruct')
  await dialog.getByLabel('材料编号').fill(sourceId)
  await dialog.getByLabel('阅读编号').fill(opened.id)
  await dialog.getByLabel('节点编号').fill('N0')
  await dialog.getByLabel('焦点').fill('户籍边界焦点')
  await dialog.getByLabel('视角').fill('经济角度\n社会角度')
  await previewAndConfirmAction(page)
  await expect(page.getByRole('button', { name: '预览本次领读' })).toBeVisible()
  const branchPreviewResponse = page.waitForResponse(
    (r) =>
      r.url().endsWith('/reading-graph') &&
      r.request().method() === 'POST' &&
      r.request().postDataJSON()?.action === 'preview',
  )
  await page.getByRole('button', { name: '预览本次领读' }).click()
  const branchPreview = await (await branchPreviewResponse).json()
  expect(branchPreview).toMatchObject({ calls: 2, prior: [], readingId: opened.id })
  expect(branchPreview.operation).toMatchObject({
    method: 'reconstruct',
    nodeId: 'N0',
    focus: '户籍边界焦点',
    lenses: ['经济角度', '社会角度'],
  })
  await page.getByRole('button', { name: '批准本次领读' }).click()
  await expect
    .poll(async () => (await api(page, graphPath + '?readingId=' + opened.id)).nodes.length, {
      timeout: 30000,
    })
    .toBe(3)
  const branchRequests = (await modelRequests(service.modelLog)).filter((request) =>
    JSON.stringify(request.body).includes('# Reading action:'),
  )
  expect(branchRequests).toHaveLength(3)
  const economic = branchRequests.find((request) => JSON.stringify(request.body).includes('经济角度'))
  const social = branchRequests.find((request) => JSON.stringify(request.body).includes('社会角度'))
  expect(economic).toBeTruthy()
  expect(social).toBeTruthy()
  expect(JSON.stringify(economic.body)).toContain('户籍边界焦点')
  expect(JSON.stringify(economic.body)).not.toContain('社会角度')
  expect(JSON.stringify(social.body)).not.toContain('经济角度')

  await home(page, workspaceId)
  dialog = await actionCard(page, '重读', '/read reread')
  await dialog.getByLabel('材料编号').fill(sourceId)
  await dialog.getByLabel('阅读编号').fill(opened.id)
  await dialog.getByLabel('节点编号').fill('N1')
  await dialog.getByLabel('使用节点').fill('N2')
  await dialog.getByLabel('焦点').fill('重读焦点')
  await previewAndConfirmAction(page)
  await expect(page.getByRole('button', { name: '预览本次领读' })).toBeVisible()
  const rereadPreviewResponse = page.waitForResponse(
    (r) =>
      r.url().endsWith('/reading-graph') &&
      r.request().method() === 'POST' &&
      r.request().postDataJSON()?.action === 'preview',
  )
  await page.getByRole('button', { name: '预览本次领读' }).click()
  const rereadResponse = await rereadPreviewResponse
  const rereadPreview = await rereadResponse.json()
  const rereadOperation = rereadResponse.request().postDataJSON().requestId as string
  expect(rereadPreview.operation).toMatchObject({
    method: 'reread',
    nodeId: 'N1',
    using: ['N2'],
    focus: '重读焦点',
  })
  await page.getByRole('button', { name: '批准本次领读' }).click()
  await expect
    .poll(
      async () => {
        const graph = await api(page, graphPath + '?readingId=' + opened.id)
        return (
          graph.operations[0]?.requestId === rereadOperation && graph.operations[0]?.status === 'completed'
        )
      },
      { timeout: 30000 },
    )
    .toBe(true)
  const rereadRequest = (await modelRequests(service.modelLog)).at(-1)
  expect(JSON.stringify(rereadRequest.body)).toContain('重读焦点')
  expect(JSON.stringify(rereadRequest.body)).toContain('N1')
  expect(JSON.stringify(rereadRequest.body)).toContain('N2')

  const before = (await modelRequests(service.modelLog)).length
  const wrongNode = await status(page, graphPath, {
    action: 'preview',
    requestId: crypto.randomUUID(),
    readingId: opened.id,
    revision: 3,
    model: 'local-fixture/local-model',
    operation: { method: 'generate', nodeId: 'N999' },
  })
  expect(wrongNode.status).toBe(409)
  const foreignWorkspace = (await api(page, '/workspaces', { name: '其他项目' })).id
  const foreignMaterial = await uploadText(page, foreignWorkspace, '其他.txt', materialText)
  const foreignGraph = await api(page, '/workspaces/' + foreignWorkspace + '/reading-graph', {
    action: 'open',
    requestId: crypto.randomUUID(),
    question: '其他领读',
    materials: [{ sourceId: foreignMaterial.id, ranges: [{ first: 1, last: 1 }] }],
  })
  const foreign = await status(page, graphPath, {
    action: 'preview',
    requestId: crypto.randomUUID(),
    readingId: foreignGraph.id,
    revision: 0,
    model: 'local-fixture/local-model',
    operation: { method: 'overview', nodeId: 'N0' },
  })
  expect(foreign.status).toBe(404)
  const current = await api(page, graphPath + '?readingId=' + opened.id)
  const paragraph = page.getByRole('checkbox', { name: /带入研究段落/ }).last()
  await expect(paragraph).not.toBeChecked()
  await paragraph.check()
  await page.getByRole('button', { name: '带入正式研究' }).click()
  await expect(page.getByRole('region', { name: '领读交接' })).toBeVisible()
  await page.getByLabel('本次调用上限').fill('3')
  await page.getByRole('button', { name: '生成计划' }).click()
  await expect(page.getByRole('button', { name: '批准并开始' })).toBeVisible()
  const scoped = await api(page, '/workspaces/' + workspaceId + '/desk')
  expect(scoped.runs[0].readingSelections).toHaveLength(1)
  expect(scoped.runs[0].readingSelections[0]).toMatchObject({
    readingId: opened.id,
    revision: current.revision,
    originNumbers: [1],
  })
  expect(scoped.runs[0].chosen).toHaveLength(0)
  await page.getByRole('button', { name: '移除全部领读交接' }).click()
  await expect(page.getByRole('button', { name: '移除全部领读交接' })).toHaveCount(0)
  expect((await modelRequests(service.modelLog)).length).toBe(before)
  const desk = await api(page, '/workspaces/' + workspaceId + '/desk')
  expect(desk.runs[0].planVersion).toBe(2)
  expect(desk.runs[0].readingSelections ?? []).toHaveLength(0)
  await api(page, '/workspaces/' + workspaceId + '/desk', {
    action: 'privacy',
    requestId: crypto.randomUUID(),
    revision: desk.revision,
    sourceId,
    localOnly: true,
  })
  const revoked = await status(page, graphPath, {
    action: 'preview',
    requestId: crypto.randomUUID(),
    readingId: opened.id,
    revision: current.revision,
    model: 'local-fixture/local-model',
    operation: { method: 'generate', nodeId: 'N1' },
  })
  expect(revoked.status).toBe(403)
  expect((await modelRequests(service.modelLog)).length).toBe(before)
  const finalGraph = await api(page, graphPath + '?readingId=' + opened.id)
  service.observations.reading = {
    readingId: opened.id,
    branchPreview,
    rereadPreview,
    rejections: {
      wrongNode: wrongNode.status,
      foreignReading: foreign.status,
      revokedMaterial: revoked.status,
    },
    persistedGraph: {
      revision: finalGraph.revision,
      used: finalGraph.used,
      blocked: finalGraph.blocked,
      nodes: finalGraph.nodes.map((node: any) => ({
        id: node.id,
        parents: node.parents,
        lens: node.lens,
        sections: node.sections.length,
      })),
      operations: finalGraph.operations.map((operation: any) => ({
        requestId: operation.requestId,
        method: operation.method,
        status: operation.status,
      })),
    },
  }
  await page.screenshot({ path: join(info.outputPath(), 'reading.png'), fullPage: true })
})

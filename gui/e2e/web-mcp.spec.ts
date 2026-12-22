import { expect, test, type Page } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { once } from 'node:events'
import { join, resolve } from 'node:path'
import { createInterface } from 'node:readline'

type Fixture = {
  origin: string
  pairCode: string
  workspaceId: string
  fixtures: Record<string, string>
}

const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
const python =
  process.env.MISAKA_TEST_PYTHON ||
  join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const built = process.env.MISAKA_TEST_WEB || resolve('apps/web/dist')
const evidenceDir = process.env.WEB_MCP_EVIDENCE

async function openFixture(page: Page, onApi?: (method: string, path: string, status: number) => void) {
  const args = ['-m', 'tests.serve.web_mcp_live', '--ui-dir', built]
  if (evidenceDir) args.push('--evidence-dir', evidenceDir)
  const proc: ChildProcess = spawn(python, args, {
    cwd: root,
    env: { ...process.env, MISAKA_TELEMETRY: '0', PYTHONDONTWRITEBYTECODE: '1' },
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const lines = createInterface(proc.stdout!)
  const first = new Promise<Fixture>((ok, fail) => {
    lines.once('line', (line) => {
      try {
        ok(JSON.parse(line) as Fixture)
      } catch (error) {
        fail(error)
      }
    })
    once(proc, 'exit').then(([code]) => fail(new Error('Fixture exited ' + code)))
  })
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('response', (r) => {
    const u = new URL(r.url())
    onApi?.(r.request().method(), u.pathname, r.status())
  })
  const fixture = await first
  await page.goto(fixture.origin)
  await page.getByLabel('配对码').fill(fixture.pairCode)
  await page.getByRole('button', { name: '连接工作台' }).click()
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
  const stop = async () => {
    await page.close().catch(() => {})
    if (proc.exitCode === null) {
      const exited = once(proc, 'exit')
      proc.stdin!.end('\n')
      await exited
    }
    lines.close()
    expect(errors).toEqual([])
  }
  return { fixture, stop, errors }
}

async function openConnections(page: Page) {
  await page
    .getByRole('button', { name: /^插件市场/ })
    .first()
    .click()
  const modal = page.getByRole('dialog', { name: '插件市场' })
  await modal.getByRole('button', { name: '资料连接', exact: true }).click()
  return { modal, web: modal.locator('.web-services'), connections: modal.locator('.tools-panel') }
}

async function chooseOption(page: Page, label: string, text: string) {
  const select = page.getByLabel(label)
  const value = await select
    .locator('option')
    .evaluateAll(
      (options, want) =>
        (options.find((o) => o.textContent?.includes(want)) as HTMLOptionElement | undefined)?.value,
      text,
    )
  expect(value, `${label} option containing ${text}`).toBeTruthy()
  await select.selectOption(value!)
}

test('web twenty operations, preview/confirm and official device login through the built GUI', async ({
  page,
}) => {
  test.setTimeout(120000)
  page.setDefaultTimeout(15000)
  const seen: { method: string; path: string; status: number }[] = []
  const { stop } = await openFixture(page, (method, path, status) => seen.push({ method, path, status }))
  try {
    const { web } = await openConnections(page)
    await expect(web.getByText(/20.*11.*9/)).toBeVisible()
    await expect(web.locator('table.web-matrix tbody tr')).toHaveCount(20)
    await expect(web.locator('table.web-matrix tbody tr.restricted')).toHaveCount(9)
    await expect(web.getByRole('button', { name: /接管浏览器|网关登录|安装浏览器/ })).toHaveCount(0)

    // Local reads resolve against the local service only; nothing is previewed or sent to a provider.
    const before = seen.length
    await expect(web.getByText('Tavily').first()).toBeVisible()
    await expect(web.locator('.web-credential-list')).toBeVisible()
    for (const row of seen.slice(before)) {
      expect(['/api/v1/web', '/api/v1/service-catalog']).toContain(row.path)
      expect(row.status).toBe(200)
    }
    expect(
      seen.slice(before).some((row) => row.path === '/api/v1/web/preview' && row.method === 'POST'),
    ).toBe(false)

    // Configuration write: preview, then confirm with the preview digest.
    await web.getByText('设置或移除配置').click()
    await web.getByLabel('Web 配置键').fill('backend')
    await web.getByLabel('Web 配置新值').fill('tavily')
    await web.getByRole('button', { name: '预览设置' }).click()
    await expect(web.getByText(/确认 Web 操作/)).toBeVisible()
    await expect(web.getByText('新值已隐藏，不会回显。')).toBeVisible()
    await expect(web.locator('.tool-confirm')).not.toContainText('tavily')
    const previewCall = seen.find((r) => r.path === '/api/v1/web/preview' && r.status === 200)
    expect(previewCall).toBeTruthy()
    const executeCall = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/web/execute') && r.request().method() === 'POST',
    )
    await web.getByRole('button', { name: '确认执行' }).click()
    expect((await executeCall).status()).toBe(200)
    await expect(web.getByRole('status')).toContainText('已按预览执行')
    await expect(web.locator('.web-status-grid').first()).toContainText('tavily')

    // Official device login: only URL, user code and polling ticket are visible; the token is not.
    await web.getByLabel('xAI 账户标签').fill('gui-xai')
    await web.getByRole('button', { name: '开始官方设备登录' }).click()
    await expect(web.getByText('官方登录回执')).toBeVisible()
    await expect(web.getByText('https://auth.x.ai/device')).toBeVisible()
    await expect(web.locator('strong', { hasText: 'ABCD-EFGH' })).toBeVisible()
    await expect(web.getByText('官方登录已完成并保存到本机。')).toBeVisible({ timeout: 15000 })
    await expect(web.locator('.market-list', { hasText: 'gui-xai' })).toContainText('gui-xai')
    expect(await web.textContent()).not.toContain('xai-fixture')
    await web
      .locator('.market-list article', { hasText: 'gui-xai' })
      .getByRole('button', { name: '撤销本机登录' })
      .click()
    await expect(web.getByText(/确认 Web 操作/)).toBeVisible()
    const logoutCall = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/web/execute') && r.request().method() === 'POST',
    )
    await web.getByRole('button', { name: '确认执行' }).click()
    expect((await logoutCall).status()).toBe(200)
    await expect(web.locator('.market-list', { hasText: 'gui-xai' })).toHaveCount(0)
    await expect(web.getByText('尚无本机 xAI 账户。')).toBeVisible()
  } finally {
    await stop()
  }
})

test('mcp six providers, multi-account isolation, write confirmation, unknown reconcile and revoke in the GUI', async ({
  page,
}) => {
  test.setTimeout(180000)
  page.setDefaultTimeout(20000)
  const { fixture, stop } = await openFixture(page)
  try {
    // This acceptance run stays loopback-only: disable the market's public seed refresh before opening the modal.
    const token = await page.evaluate(() => sessionStorage.getItem('pair'))
    expect(token).toBeTruthy()
    const filters = await page.request.post(
      `${fixture.origin}/api/v1/workspaces/${fixture.workspaceId}/market/filters`,
      {
        headers: {
          Authorization: 'Bearer ' + token,
          Origin: fixture.origin,
          'Content-Type': 'application/json',
        },
        data: { enabled: false, hidden: [], interests: [] },
      },
    )
    expect(filters.ok()).toBeTruthy()
    const { modal, connections } = await openConnections(page)
    await connections.locator('summary', { hasText: '工具绑定与写入' }).click()
    const panel = connections.locator('.mcp-account-panel')
    await expect(panel.getByText('MCP 多账户')).toBeVisible()
    await expect(panel.locator('.mcp-provider-grid article')).toHaveCount(6)
    for (const name of ['GitHub', 'Notion', 'Obsidian', 'Zotero', '本地文件夹', '通用 MCP']) {
      await expect(panel.locator('.mcp-provider-grid')).toContainText(name)
    }
    const provider = panel.getByLabel('MCP 提供者')
    const add = panel.getByRole('button', { name: /添加并获取回执|在浏览器授权 Notion/ })

    // GitHub: two synthetic accounts preloaded in the fixture's protected vault.
    await provider.selectOption('github')
    for (const account of ['github-alpha', 'github-beta']) {
      await panel.getByLabel('GitHub 账户').selectOption(account)
      await add.click()
      await expect(connections.locator('.mcp-account-row', { hasText: account })).toBeVisible()
    }

    // Notion: loopback OAuth in the built GUI, two separate accounts.
    await provider.selectOption('notion')
    for (const account of ['notion-alpha', 'notion-beta']) {
      await panel.getByLabel('MCP 账户名称').fill(account)
      await add.click()
      const link = panel.getByRole('link', { name: '打开官方授权页' })
      await expect(link).toBeVisible()
      const authUrl = await link.getAttribute('href')
      expect(authUrl).toBeTruthy()
      const callback = await page.request.get(authUrl!)
      expect(callback.ok()).toBeTruthy()
      await expect(panel.getByText('已连接 Notion，请在下方选择操作。')).toBeVisible({ timeout: 15000 })
      await expect(connections.locator('.mcp-account-row', { hasText: account })).toBeVisible()
    }

    // Zotero, Obsidian and folder are local adapters.
    await provider.selectOption('zotero')
    await add.click()
    await expect(connections.locator('.mcp-account-row', { hasText: 'Zotero · 本机个人库' })).toBeVisible()

    await provider.selectOption('obsidian')
    for (const [account, key] of [
      ['obsidian-a', 'obsidianA'],
      ['obsidian-b', 'obsidianB'],
    ] as const) {
      await panel.getByLabel('MCP 账户名称').fill(account)
      await panel.getByLabel('MCP 本机目录').fill(fixture.fixtures[key])
      await add.click()
      await expect(connections.locator('.mcp-account-row', { hasText: account })).toBeVisible()
    }

    await provider.selectOption('folder')
    await panel.getByLabel('MCP 账户名称').fill('folder-a')
    await panel.getByLabel('MCP 本机目录').fill(fixture.fixtures.folder)
    await add.click()
    await expect(connections.locator('.mcp-account-row', { hasText: 'folder-a' })).toBeVisible()

    // Generic MCP: two accounts isolate the same tool name by grant.
    await provider.selectOption('generic')
    for (const account of ['generic-alpha', 'generic-beta']) {
      await panel.getByLabel('MCP 账户名称').fill(account)
      await panel.getByLabel('MCP 服务地址').fill(fixture.fixtures.generic)
      await panel.getByLabel('MCP 访问令牌').fill(account.replace('generic-', 'generic-fixture-'))
      await add.click()
      await expect(connections.locator('.mcp-account-row', { hasText: account })).toBeVisible()
      expect(await panel.getByLabel('MCP 访问令牌').inputValue()).toBe('')
    }
    await expect(connections.locator('.mcp-account-row')).toHaveCount(10)
    expect(await modal.textContent()).not.toContain('generic-fixture-')
    expect(await modal.textContent()).not.toContain('gh-fixture-')

    // Local tool catalogue search and default-account selection leave receipts.
    await panel.getByText('检索工具与查询回执').click()
    await panel.getByLabel('MCP 工具检索').fill('search_notes')
    await panel.getByRole('button', { name: '检索本机目录' }).click()
    const searchReceipt = panel.getByText(/检索回执 /)
    await expect(searchReceipt).toBeVisible()
    const match = /检索回执\s*(\S+)/.exec((await searchReceipt.textContent()) ?? '')
    expect(match?.[1]).toBeTruthy()
    const noteMatches = panel.locator('.market-list article', { hasText: 'mcp.search_notes' })
    await expect(noteMatches).toHaveCount(4)
    await noteMatches
      .filter({ hasText: 'generic-beta' })
      .getByRole('button', { name: '选为默认账户' })
      .click()
    await expect(panel.getByText(/回执 /).last()).toBeVisible()
    await panel.getByLabel('MCP 回执编号').fill(match![1])
    await panel.getByRole('button', { name: '查询本机回执' }).click()
    await expect(panel.locator('pre[role="status"]')).toContainText('"action": "search"')

    // A read call on generic-beta is confirmed explicitly and returns that account's result.
    await connections.getByLabel('单独使用工具').selectOption('mcp.search_notes')
    await chooseOption(page, '本次使用的连接', 'generic-beta')
    await connections.getByLabel('检索词').fill('same')
    await connections.getByRole('button', { name: '预览操作' }).click()
    await expect(connections.getByText('确认调用此工具')).toBeVisible()
    await expect(connections.locator('.tool-confirm')).toContainText('generic-beta')
    await connections.getByRole('button', { name: '确认调用此工具' }).click()
    await expect(connections.locator('.tool-box > .tool-result')).toContainText('generic-beta')

    // Write access is granted per role/account, then every write still previews and confirms.
    for (const account of ['generic-alpha', 'generic-beta']) {
      const row = connections.locator('.mcp-account-row', { hasText: account })
      await row.getByLabel('MCP 角色权限').selectOption('write')
      await row.getByRole('button', { name: '授权角色' }).click()
      await expect(panel.getByText(/回执 /).last()).toBeVisible()
      await expect(row).toContainText('author:read+write')
    }
    await connections.getByLabel('单独使用工具').selectOption('mcp.create_note')
    await chooseOption(page, '本次使用的连接', 'generic-alpha')
    await connections.getByLabel('path', { exact: true }).fill('created.md')
    await connections.getByLabel('content', { exact: true }).fill('created')
    await connections.getByRole('button', { name: '预览操作' }).click()
    await expect(connections.locator('.tool-confirm')).toContainText('generic-alpha')
    await connections.getByRole('button', { name: '确认调用此工具' }).click()
    await expect(connections.locator('.tool-box > .tool-result')).toContainText('已完成')
    await expect(connections.locator('.tool-box > .tool-result')).toContainText('generic-alpha')
    await expect(connections.locator('.tool-box > .tool-result')).not.toContainText('generic-beta')

    // Unknown result: shown as unknown, reconcile never replays the write.
    await chooseOption(page, '本次使用的连接', 'generic-beta')
    await connections.getByLabel('path', { exact: true }).fill('unknown.md')
    await connections.getByLabel('content', { exact: true }).fill('unknown result')
    await connections.getByRole('button', { name: '预览操作' }).click()
    await expect(connections.locator('.tool-confirm')).toContainText('generic-beta')
    await connections.getByRole('button', { name: '确认调用此工具' }).click()
    const history = connections.locator('.tool-log')
    await expect(history.locator('summary')).toBeVisible()
    await history.locator('summary').click()
    await expect(history.getByText('mcp.create_note · 结果未知')).toBeVisible()
    await history.getByRole('button', { name: '回查目标，不重复写入' }).click()
    await expect(connections.getByRole('alert').first()).toContainText('保留未知状态')
    await expect(history.getByText('mcp.create_note · 结果未知')).toBeVisible()

    // Reconnect rotates the grant; revoke takes effect immediately for the next call.
    const alphaRow = connections.locator('.mcp-account-row', { hasText: 'generic-alpha' })
    await alphaRow.getByRole('button', { name: '重连', exact: true }).click()
    await alphaRow.getByRole('button', { name: '确认重连' }).click()
    await expect(panel.getByText(/回执 /).last()).toBeVisible()
    const betaRow = connections.locator('.mcp-account-row', { hasText: 'generic-beta' })
    await betaRow.getByRole('button', { name: '撤销账户授权' }).click()
    await betaRow.getByRole('button', { name: '确认撤权' }).click()
    await expect(betaRow).toContainText('已撤权')
    const revokedOption = connections
      .getByLabel('本次使用的连接')
      .locator('option')
      .filter({ hasText: 'generic-beta' })
    await expect(revokedOption).toHaveCount(1)
    await expect(revokedOption).toBeDisabled()
    await expect(connections.getByRole('button', { name: '预览操作' })).toHaveCount(0)
  } finally {
    await stop()
  }
  if (evidenceDir) {
    const saved = await import('node:fs/promises').then((fs) =>
      fs.readFile(join(evidenceDir, 'service-summary.json'), 'utf8'),
    )
    const data = JSON.parse(saved) as {
      networkViolations: string[]
      vaultEntries: number
      toolCalls: { provider: string; account: string; tool: string; args: Record<string, string> }[]
      accounts: { provider: string; account: string; revoked: boolean }[]
    }
    expect(data.networkViolations).toEqual([])
    expect(data.vaultEntries).toBe(5)
    expect(new Set(data.accounts.map((row) => row.provider))).toEqual(
      new Set(['github', 'notion', 'obsidian', 'zotero', 'folder', 'generic']),
    )
    const writes = data.toolCalls.filter((row) => row.tool === 'create_note')
    expect(writes.filter((row) => row.account === 'generic-alpha')).toHaveLength(1)
    expect(writes.filter((row) => row.account === 'generic-beta')).toHaveLength(1)
    expect(writes.find((row) => row.account === 'generic-beta')?.args.path).toBe('unknown.md')
  }
})

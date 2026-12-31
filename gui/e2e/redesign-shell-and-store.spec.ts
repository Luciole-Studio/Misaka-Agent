import { expect, test, type Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { createInterface } from 'node:readline'

const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
const python =
  process.env.MISAKA_TEST_PYTHON ||
  join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

const FAKE_STDIO_MCP = `import json, sys
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "e2e-stdio-mcp", "version": "0.1.0"},
            },
        }
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "tools": [
                    {
                        "name": "echo_note",
                        "description": "Read-only echo test tool",
                        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
                        "annotations": {"readOnlyHint": True, "destructiveHint": False},
                    }
                ]
            },
        }
    elif method == "tools/call":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {"content": [{"type": "text", "text": "echo-ok"}]},
        }
    else:
        resp = {"jsonrpc": "2.0", "id": mid, "result": {}}
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
`

async function startService(page: Page, mode: 'research' | 'controls' = 'research') {
  const proc = spawn(python, ['-B', 'e2e/service.py', root, mode], {
    env: {
      ...process.env,
      PYTHONDONTWRITEBYTECODE: '1',
      MISAKA_TELEMETRY: '0',
      ...(mode === 'controls' ? { MISAKA_OFFLINE: '1' } : {}),
    },
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const pipe = createInterface(proc.stdout)
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  const [line] = await Promise.race([
    once(pipe, 'line'),
    once(proc, 'exit').then(([code]) => {
      throw new Error('Local test service stopped before ready: ' + code)
    }),
  ])
  const { origin, pairCode } = JSON.parse(String(line)) as { origin: string; pairCode: string }

  await page.goto(origin)
  await page.getByLabel('配对码').fill(pairCode)
  await page.getByRole('button', { name: '连接工作台', exact: true }).click()
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()

  const apiCall = async (method: string, path: string, data?: unknown) => {
    const token = await page.evaluate(() => sessionStorage.getItem('pair'))
    expect(token).toBeTruthy()
    const res = await page.request.fetch(origin + '/api/v1' + path, {
      method,
      headers: { Origin: origin, Authorization: 'Bearer ' + token },
      ...(data === undefined ? {} : { data }),
    })
    return { status: res.status(), body: await res.json() }
  }

  const stop = async () => {
    if (proc.exitCode === null) {
      const closed = once(proc, 'close')
      proc.stdin.end('\n')
      await closed
    }
    pipe.close()
    expect(errors).toEqual([])
  }

  return { origin, apiCall, stop }
}

async function saveShot(page: Page, filename: string) {
  if (!process.env.SHOTS_DIR) return
  await mkdir(process.env.SHOTS_DIR, { recursive: true })
  await page.screenshot({ path: join(process.env.SHOTS_DIR, filename) })
}

test('minimal shell, Escape stack, dual-viewport layout, and Store screenshots', async ({ page }) => {
  test.setTimeout(120000)
  page.setDefaultTimeout(12000)
  const svc = await startService(page)
  try {
    const nav = page.getByRole('navigation', { name: '项目与对话' })

    // 1. Minimal single-layer shell invariants (defaults to collapsed 56px DeepSeek-style icon rail)
    await expect(page.locator('.menubar')).toHaveCount(0)
    const topHeight = await page.locator('header.top').evaluate((el) => el.getBoundingClientRect().height)
    expect(topHeight).toBeLessThanOrEqual(48)
    await expect(nav).toHaveAttribute('data-rail', 'collapsed')
    const quickCount = await page.locator('.home-quick-row .home-quick-pill').count()
    expect(quickCount).toBeGreaterThanOrEqual(2)
    expect(quickCount).toBeLessThanOrEqual(4)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)

    // Capture Dark + Light home screenshots at 1440x900
    const themeToggle = nav.getByRole('button', { name: /切换为(浅色|深色)/ })
    const initialLabel = (await themeToggle.getAttribute('aria-label')) || ''
    if (initialLabel.includes('深色')) {
      await saveShot(page, 'final-home-light-1440.png')
      await themeToggle.click()
      await saveShot(page, 'final-home-dark-1440.png')
    } else {
      await saveShot(page, 'final-home-dark-1440.png')
      await themeToggle.click()
      await saveShot(page, 'final-home-light-1440.png')
      await nav.getByRole('button', { name: '切换为深色' }).click()
    }

    // 2. Rail expand/collapse toggle
    await nav.locator('.side-brand-btn').click()
    await expect(nav).toHaveAttribute('data-rail', 'expanded')
    await nav.locator('.side-brand-btn').click()
    await expect(nav).toHaveAttribute('data-rail', 'collapsed')

    // 3. ContextDrawer + modal-over-drawer Escape stack + focus restore
    const libraryBtn = nav.getByRole('button', { name: '材料库', exact: true })
    await libraryBtn.click()
    const drawer = page.getByRole('complementary', { name: '项目材料' })
    await expect(drawer).toBeVisible()

    // Open blocking UnifiedSearchModal over the open drawer
    await nav.getByRole('button', { name: '搜索', exact: true }).click()
    const modal = page.locator('dialog[open]')
    await expect(modal).toBeVisible()

    // Click top-layer scope tabs inside <dialog> -> switches cleanly without closing modal
    const scopeTablist = modal.getByRole('tablist', { name: '切换搜索范围' })
    await scopeTablist.getByRole('tab', { name: '跨项目搜索' }).click()
    await expect(scopeTablist.getByRole('tab', { name: '跨项目搜索' })).toBeFocused()
    await saveShot(page, 'final-search-modal-1440.png')
    await scopeTablist.getByRole('tab', { name: '当前项目' }).click()
    await expect(scopeTablist.getByRole('tab', { name: '当前项目' })).toBeFocused()

    // First Escape closes only the top blocking modal; drawer stays open
    await page.keyboard.press('Escape')
    await expect(page.locator('dialog[open]')).toBeHidden()
    await expect(drawer).toBeVisible()

    // Second Escape closes the drawer cleanly
    await page.keyboard.press('Escape')
    await expect(drawer).toBeHidden()

    // 4. Full-canvas StoreView (Scheme B) + 1440px & 390px screenshots
    await nav.getByRole('button', { name: '插件市场', exact: true }).click()
    const store = page.locator('.market-canvas')
    await expect(store).toBeVisible()
    await expect(store.getByRole('navigation', { name: '市场目录' })).toContainText('139')
    await expect(store.getByText('高级运维中心')).toHaveCount(0)
    await saveShot(page, 'final-store-dark-1440.png')

    // Restore the expanded desktop preference on mobile, then interact through the drawer.
    await nav.locator('.side-brand-btn').click()
    expect(await page.evaluate(() => localStorage.getItem('misaka:sidebar'))).toBe('open')
    await page.setViewportSize({ width: 390, height: 844 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
    await expect.poll(() => page.locator('.bodyarea').evaluate((el) => el.clientWidth)).toBeGreaterThan(360)
    await saveShot(page, 'final-store-narrow-390.png')
    // Seed a local, user-authored method, bind its tool in the drawer, then verify persistence.
    const ws = (await svc.apiCall('GET', '/workspaces')).body.workspaces[0].id
    const base = '/workspaces/' + ws
    const title = '核对统计比例'
    const preview = await svc.apiCall('POST', base + '/market/preview', {
      source: 'personal', title, instruction: '按分母核对，并引用具体出处。', tools: ['table.calculate'],
    })
    expect(preview.status).toBe(200)
    const { id, version, digest } = preview.body
    const installed = await svc.apiCall('POST', base + '/store/install', {
      id, version, digest, action: 'install', trustConfirmed: false,
    })
    expect(installed.status).toBe(200)
    const projectReady = page.waitForResponse((response) =>
      response.url().endsWith('/api/v1/workspaces') && response.status() === 200,
    )
    await page.reload()
    await projectReady
    await page.locator('header.top').getByRole('button', { name: '展开侧栏' }).click()
    await expect(nav.locator('.side-expanded-body')).toHaveCSS('flex-direction', 'column')
    await expect(nav.locator('.side-expanded-body')).toBeVisible()
    await expect.poll(() => page.locator('.bodyarea').evaluate((el) => el.clientWidth)).toBeGreaterThan(360)
    await saveShot(page, 'final-sidebar-open-390.png')
    await nav.getByRole('button', { name: '插件市场', exact: true }).click()
    await expect(store).toBeVisible()
    await page.setViewportSize({ width: 1440, height: 900 })

    const card = store.locator('.store-card', { hasText: title })
    await card.click()
    const detail = page.getByRole('complementary', { name: title })
    await expect(detail.locator('.store-badge').filter({ hasText: '我的方法' })).toBeVisible()
    await expect(detail).not.toContainText('所需外部工具')
    expect(await detail.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
    await detail.getByRole('checkbox').check()
    await detail.getByRole('button', { name: '确认绑定所选工具' }).click()
    await expect(detail.getByRole('button', { name: '解除工具绑定' })).toBeVisible()
    await saveShot(page, 'final-tool-binding-1440.png')
    await page.keyboard.press('Escape')
    await card.click()
    await expect(detail.getByRole('button', { name: '解除工具绑定' })).toBeVisible()
    const tools = await svc.apiCall('GET', base + '/market/tools')
    expect(tools.body.bindings[id + '@' + digest].requires).toEqual(['table.calculate'])
    await page.keyboard.press('Escape')

    // ConnectionsView screenshot (wait for templates to finish rendering)
    await store.getByRole('button', { name: '连接与集成', exact: true }).click()
    await expect(store.getByRole('heading', { name: '本地 stdio MCP 服务' })).toBeVisible()
    await expect(store.getByRole('heading', { name: 'MCP 目录与常用模板' })).toBeVisible()
    await expect(store.locator('.conn-card').first()).toBeVisible()
    await saveShot(page, 'final-connections-1440.png')
  } finally {
    await svc.stop()
  }
})

test('store install, script trust confirmation, drawer Escape preservation, and slash command bridge', async ({
  page,
}) => {
  test.setTimeout(120000)
  page.setDefaultTimeout(12000)
  const svc = await startService(page)
  try {
    const nav = page.getByRole('navigation', { name: '项目与对话' })
    await nav.getByRole('button', { name: '插件市场', exact: true }).click()
    const store = page.locator('.market-canvas')
    await expect(store).toBeVisible()
    await expect(store.locator('.store-card').first()).toBeVisible()

    const wsRes = await svc.apiCall('GET', '/workspaces')
    const wid = wsRes.body.workspaces[0].id as string
    const catRes = await svc.apiCall('GET', `/workspaces/${wid}/store/catalog`)
    expect(catRes.status).toBe(200)
    const items = catRes.body.items as Array<{
      id: string
      name: string
      title: string
      trustTier: string
      hasScripts: boolean
      isUpstreamStub: boolean
    }>
    const pureSkill = items.find((i) => i.trustTier === 'bundled_offline' && !i.hasScripts && !i.isUpstreamStub)
    const scriptSkill = items.find((i) => i.hasScripts && !i.isUpstreamStub)
    expect(pureSkill).toBeTruthy()
    expect(scriptSkill).toBeTruthy()

    // 1. 1-click install pure-text optional skill + Escape preserves search
    const searchBox = store.getByLabel('搜索插件与技能')
    await searchBox.fill(pureSkill!.name)
    await store.locator('.store-card', { hasText: pureSkill!.title }).first().click()
    const pureDrawer = page.getByRole('complementary', { name: pureSkill!.title })
    await expect(pureDrawer).toBeVisible()
    await pureDrawer.getByRole('button', { name: /安装并启用/ }).click()
    await expect(pureDrawer.getByRole('button', { name: '在当前项目停用' })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(pureDrawer).toBeHidden()
    await expect(searchBox).toHaveValue(pureSkill!.name)

    // 2. Script-bearing skill requires 1-step trust confirmation + explicit sandbox banner
    await searchBox.fill(scriptSkill!.name)
    await store.locator('.store-card', { hasText: scriptSkill!.title }).first().click()
    const scriptDrawer = page.getByRole('complementary', { name: scriptSkill!.title })
    await expect(scriptDrawer).toBeVisible()
    await expect(scriptDrawer).toContainText('桌面端仅注入文字指导，脚本仅在 CLI 中运行')
    await scriptDrawer.getByRole('button', { name: /信任并启用/ }).click()
    await expect(scriptDrawer.getByRole('button', { name: '在当前项目停用' })).toBeVisible()
    await page.keyboard.press('Escape')

    // 3. Return to chat and verify installed global skill appears in '/' slash menu
    await page.getByRole('button', { name: '返回对话' }).click()
    const composerInput = page.locator('textarea').first()
    await expect(composerInput).toBeVisible()
    await composerInput.fill('/')
    await expect(page.getByText(pureSkill!.name, { exact: false }).first()).toBeVisible()
    await composerInput.fill('')
    await page.getByTitle('技能与方法', { exact: true }).first().click()
    await page.locator('.method-list .result').filter({ hasText: pureSkill!.title }).first().click()
    await composerInput.fill('请用所选技能概述材料。')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    const confirmation = page.getByRole('dialog').getByRole('button', { name: '确认发送', exact: true })
    await expect(confirmation).toBeVisible()
    const submitted = page.waitForResponse(
      (r) => r.url().endsWith('/commands') && r.request().method() === 'POST',
    )
    await confirmation.click()
    const response = await submitted
    expect(response.ok(), await response.text()).toBe(true)
    const method = response.request().postDataJSON().methods[0]
    expect(method.id).toBe(pureSkill!.id)
    expect(method).not.toHaveProperty('research')
    expect((await response.json()).status).toMatch(/^(accepted|completed)$/)
  } finally {
    await svc.stop()
  }
})

test('local stdio MCP preview -> spawn -> running -> revoke cleanup and localOnly fail-closed', async ({
  page,
}, info) => {
  test.setTimeout(120000)
  page.setDefaultTimeout(15000)
  const svc = await startService(page)
  try {
    const mockPath = info.outputPath('mock_stdio_mcp.py')
    await writeFile(mockPath, FAKE_STDIO_MCP, 'utf8')

    const nav = page.getByRole('navigation', { name: '项目与对话' })
    await nav.getByRole('button', { name: '插件市场', exact: true }).click()
    const store = page.locator('.market-canvas')
    await store.getByRole('button', { name: '连接与集成', exact: true }).click()

    // 1. Add local stdio MCP via StdioMcpModal (preview -> confirm -> running)
    await store.getByRole('button', { name: '添加本地 stdio MCP' }).click()
    const modal = page.locator('dialog[open]')
    await expect(modal).toBeVisible()
    await modal.getByLabel('服务名称').fill('Local Echo MCP')
    await modal.getByLabel('可执行命令').fill(python)
    await modal.getByLabel('参数列表（每行一项）').fill(mockPath)
    await modal.getByRole('button', { name: '预览命令与权限' }).click()
    await expect(modal.getByRole('region', { name: '命令启动预览' })).toBeVisible()
    await modal.getByRole('button', { name: '确认并启动服务' }).click()
    await expect(modal).toBeHidden()

    const card = store.locator('.conn-card', { hasText: 'Local Echo MCP' })
    await expect(card).toBeVisible()
    await expect(card).toContainText('运行中')
    await expect(card).toContainText('PID')

    // 2. Revoke requires 1-step inline confirm, stops the process tree, and clears vault
    await card.getByRole('button', { name: '撤权' }).click()
    await card.getByRole('button', { name: '确认撤权' }).click()
    await expect(card).toContainText('已撤权')
    await expect(card.getByRole('button', { name: '重启' })).toBeDisabled()
    await expect(card.getByRole('button', { name: '撤权', exact: true })).toBeDisabled()

    // 3. Enable localOnly -> community source & online MCP registry fail closed
    const wsRes = await svc.apiCall('GET', '/workspaces')
    const wid = wsRes.body.workspaces[0].id as string
    const prefRes = await svc.apiCall('POST', '/setup/preferences', {
      scope: 'project',
      workspaceId: wid,
      revision: 0,
      values: { localOnly: true },
    })
    expect(prefRes.status).toBe(200)

    await store.getByRole('button', { name: '刷新', exact: true }).click()
    await expect(store).toContainText('仅本机模式已停用在线 MCP Registry')
    const reloadWorkspaces = page.waitForResponse(
      (res) => res.url().endsWith('/api/v1/workspaces') && res.status() === 200,
    )
    await page.reload()
    await reloadWorkspaces
    await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
    await nav.getByRole('button', { name: '插件市场', exact: true }).click()
    await expect(store).toContainText('仅本机模式已开启')
    await expect(store.getByRole('navigation', { name: '市场目录' }).getByText('社区多源')).toHaveCount(0)
  } finally {
    await svc.stop()
  }
})

test('custom theme studio: 16 presets, live WCAG preview, Ghostty import, persistence, and dual-viewport screenshots', async ({
  page,
}) => {
  test.setTimeout(120000)
  page.setDefaultTimeout(15000)
  const svc = await startService(page)
  try {
    const nav = page.getByRole('navigation', { name: '项目与对话' })
    await nav.getByRole('button', { name: '设置', exact: true }).click()
    const settingsDialog = page.getByRole('dialog', { name: '设置' })
    await expect(settingsDialog).toBeVisible()

    await settingsDialog.getByRole('button', { name: '通用与外观' }).click()
    await settingsDialog.getByRole('button', { name: '主题与界面字号' }).click()
    const studio = settingsDialog.getByLabel('主题工作室')
    await expect(studio).toBeVisible()
    await expect(studio.getByRole('button', { name: /Catppuccin/ })).toBeVisible()
    await expect(studio.getByRole('button', { name: /Flexoki/ })).toBeVisible()
    await expect(studio.getByRole('button', { name: /OLED True Black/ })).toBeVisible()

    await studio.getByRole('button', { name: /Gruvbox/ }).click()
    await settingsDialog.getByRole('button', { name: '标准', exact: true }).click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'ext:gruvbox:dark')
    await page.keyboard.press('Escape')
    await page.locator('textarea').first().fill('核对当前主题的按钮对比度')
    const send = page.locator('.send').first()
    await expect(send).toBeEnabled()
    // Enabled buttons transition from the disabled palette before reaching the theme colors.
    await expect(send).toHaveCSS('background-color', 'rgb(250, 189, 47)')
    await expect(send).toHaveCSS('color', 'rgb(17, 18, 22)')
    const contrast = await send.evaluate((button) => {
      const style = getComputedStyle(button)
      const luminance = (rgb: string) => {
        const [r, g, b] = rgb.match(/\d+/g)!.slice(0, 3).map((v) => {
          const c = Number(v) / 255
          return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
        })
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
      }
      return (luminance(style.backgroundColor) + 0.05) / (luminance(style.color) + 0.05)
    })
    expect(contrast).toBeGreaterThanOrEqual(4.5)
    await saveShot(page, 'final-gruvbox-send-1440.png')
    await nav.getByRole('button', { name: '设置', exact: true }).click()
    await settingsDialog.getByRole('button', { name: '通用与外观' }).click()
    await settingsDialog.getByRole('button', { name: '主题与界面字号' }).click()

    // 1. Switch to Catppuccin dark preset and capture 1440px screenshot
    await studio.getByRole('button', { name: /Catppuccin/ }).click()
    await expect
      .poll(() => page.evaluate(() => document.documentElement.style.getPropertyValue('--surface-0')))
      .toBe('#1e1e2e')
    await saveShot(page, 'final-theme-studio-1440.png')

    // 2. Switch to light mode + Flexoki preset and capture 1440px + 390px screenshots
    await settingsDialog.getByRole('button', { name: '浅色', exact: true }).click()
    await studio.getByRole('button', { name: /Flexoki/ }).click()
    await expect
      .poll(() => page.evaluate(() => document.documentElement.style.getPropertyValue('--surface-0')))
      .toBe('#fffcf0')
    await saveShot(page, 'final-theme-flexoki-light-1440.png')

    await page.setViewportSize({ width: 390, height: 844 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true)
    await saveShot(page, 'final-theme-narrow-390.png')
    await page.setViewportSize({ width: 1440, height: 900 })

    // 3. Custom 5-anchor live preview + WCAG badge + save + delete
    await studio.getByText('自定义配色与字体').click()
    const accentHex = studio.getByLabel('强调色 HEX')
    await accentHex.fill('#1d4ed8')
    await accentHex.blur()
    await expect(studio.getByRole('status', { name: '对比度检查' })).toContainText('通过 WCAG')

    await studio.getByLabel('主题名称').fill('E2E 书房蓝')
    await studio.getByLabel('主题标识').fill('e2e-study-blue')
    await studio.getByRole('button', { name: '保存为我的主题' }).click()
    await expect(studio.getByRole('button', { name: 'E2E 书房蓝', exact: true })).toBeVisible()

    await studio.getByRole('button', { name: '删除 E2E 书房蓝', exact: true }).click()
    await studio.getByRole('button', { name: '确认删除' }).click()
    await expect(studio.getByRole('button', { name: 'E2E 书房蓝', exact: true })).toHaveCount(0)

    // 4. Import Ghostty theme -> preview -> save -> verify zero-flash persistence across reload
    await studio.getByText('导入 / 导出主题').click()
    await studio
      .getByLabel('粘贴主题 JSON 或 Ghostty 配置')
      .fill('background = #1a1b26\nforeground = #c0caf5\npalette = 4=#7aa2f7\n')
    await studio.getByRole('button', { name: '预览导入' }).click()
    await expect(studio).toContainText('识别格式：Ghostty')
    await studio.getByRole('button', { name: '确认保存并启用' }).click()
    await expect(studio.getByText(/已导入并启用主题/)).toBeVisible()

    // Reload and confirm persisted custom theme survives cold start
    await page.reload()
    await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
    const persistedTheme = await page.evaluate(() => document.documentElement.dataset.theme || '')
    expect(persistedTheme).toContain('ext:')
  } finally {
    await svc.stop()
  }
})

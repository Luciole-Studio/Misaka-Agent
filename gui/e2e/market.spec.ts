import { expect, test } from '@playwright/test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, writeFile } from 'node:fs/promises'
import { resolve, join } from 'node:path'
import { createInterface } from 'node:readline'

test('paired market: choose a local folder, pin a method, update, roll back and review the receipt', async ({
  page,
}, info) => {
  test.setTimeout(100000)
  page.setDefaultTimeout(10000)
  const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
  const python =
    process.env.MISAKA_TEST_PYTHON ||
    join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const proc = spawn(python, ['-B', 'e2e/service.py', root, 'research'], {
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', MISAKA_TELEMETRY: '0', MISAKA_OFFLINE: '1' },
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const pipe = createInterface(proc.stdout)
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const button = (name: string | RegExp) =>
    page.getByRole('button', { name, exact: typeof name === 'string' }).first()
  const click = (name: string | RegExp) => button(name).click()
  try {
    const [line] = await Promise.race([
      once(pipe, 'line'),
      once(proc, 'exit').then(() => {
        throw new Error('Local test service stopped')
      }),
    ])
    const { origin, pairCode } = JSON.parse(line)
    const built = process.env.MISAKA_TEST_WEB
    if (built)
      await page.route('**/*', (route) => {
        const u = new URL(route.request().url())
        if (u.origin !== origin) return route.abort()
        if (u.pathname === '/') return route.fulfill({ path: join(built, 'index.html') })
        if (/^\/assets\/[\w.-]+$/.test(u.pathname)) return route.fulfill({ path: join(built, u.pathname) })
        return route.continue()
      })
    await page.goto(origin)
    await page.getByLabel('配对码').fill(pairCode)
    await click('连接工作台')
    await click(/^插件市场/)
    const panel = page.locator('.market-canvas')
    await expect(panel).toBeVisible()
    await expect(panel.getByText('史料互证')).toBeVisible()
    await expect(panel.locator('.store-card').first()).toBeVisible()
    const viewport = page.viewportSize()
    await page.setViewportSize({ width: 390, height: 760 })
    expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy()
    if (process.env.EVIDENCE_PATH)
      await page.screenshot({ path: join(process.env.EVIDENCE_PATH, 'market-narrow.png') })
    if (viewport) await page.setViewportSize(viewport)
    if (process.env.EVIDENCE_PATH)
      await page.screenshot({ path: join(process.env.EVIDENCE_PATH, 'market.png') })
    await panel.getByLabel('搜索插件与技能').fill('方志')
    await panel.getByRole('button', { name: /史料互证/ }).click()
    const drawer = page.getByRole('complementary', { name: '史料互证' })
    await expect(drawer).toBeVisible()
    await drawer.getByRole('button', { name: '安装基础版 1.0', exact: true }).click()
    await expect(drawer).toContainText('已安装 · 史料互证 1.0')
    if (process.env.EVIDENCE_PATH)
      await page.screenshot({ path: join(process.env.EVIDENCE_PATH, 'market-detail.png') })
    await drawer.getByRole('button', { name: '更新到 1.1', exact: true }).click()
    await expect(drawer).toContainText('已更新 · 史料互证 1.1')
    await drawer.getByRole('button', { name: '回退到 1.0', exact: true }).click()
    await expect(drawer).toContainText('已回退 · 史料互证 1.0')
    await drawer.getByRole('button', { name: '关闭' }).click()
    await expect(drawer).toBeHidden()
    await panel.getByRole('button', { name: '连接与集成', exact: true }).click()
    await panel.getByRole('button', { name: /展开 Zotero/ }).click()
    const directory = info.outputPath('地方志')
    await mkdir(directory, { recursive: true })
    await writeFile(join(directory, '安平.txt'), '安平县赈粮在册一百户，领粮九十户。')
    await writeFile(join(directory, '试读.md'), '此份保持未选。')
    await page.getByLabel('选择本地文件夹').setInputFiles(directory)
    await page.getByRole('checkbox', { name: /安平.txt/ }).check()
    await expect(page.getByRole('checkbox', { name: /试读.md/ })).not.toBeChecked()
    await click('核对所选版本')
    await expect(panel).toContainText('未导入')
    await click('导入所选 1 份材料')
    await expect(panel).toContainText('已导入 1 份')
    await expect(panel).toContainText('已导入项目')
    await expect(panel).not.toContainText('未导入')
    if (process.env.EVIDENCE_PATH)
      await page.screenshot({ path: join(process.env.EVIDENCE_PATH, 'market-files.png') })
    await click('共读与研究')
    await click('新建研究')
    await page.getByLabel('研究问题', { exact: true }).last().fill('请说明在册户数与领粮户数之间的关系。')
    await page.getByLabel('本次研究方法').selectOption('sources')
    await page.getByLabel('本次调用上限').fill('1')
    await click('生成计划')
    await expect(page.getByText('史料互证 · 1.0 · 总管', { exact: true })).toBeVisible()
    await click('批准并开始')
    await expect(page.getByText(/1 \/ 1 次调用/).first()).toBeVisible({ timeout: 30000 })
    await page
      .getByText(/调用记录 · 1/)
      .first()
      .click()
    await expect(page.getByText('已加载 史料互证 · 1.0 · 总管')).toBeVisible({ timeout: 30000 })
    expect(errors).toEqual([])
  } finally {
    if (proc.exitCode === null) {
      const stopped = once(proc, 'close')
      proc.stdin.end('\n')
      await stopped
    }
    pipe.close()
  }
})

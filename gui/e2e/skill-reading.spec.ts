import { expect, test } from '@playwright/test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { resolve, join } from 'node:path'
import { createInterface } from 'node:readline'

test('offline market, personal method and cross-page annotation survive reload', async ({ page }) => {
  test.setTimeout(115000)
  page.setDefaultTimeout(12000)
const root = resolve(process.env.MISAKA_TEST_AGENT || '..')
  const python =
    process.env.MISAKA_TEST_PYTHON ||
    join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const child = spawn(python, ['-B', 'e2e/service.py', root, 'local'], {
    env: { ...process.env, MISAKA_OFFLINE: '1', MISAKA_TELEMETRY: '0', PYTHONDONTWRITEBYTECODE: '1' },
    stdio: ['pipe', 'pipe', 'inherit'],
  })
  const pipe = createInterface(child.stdout)
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const click = async (name: string | RegExp) =>
    page
      .getByRole('button', { name, exact: typeof name === 'string' })
      .first()
      .click()
  const shot = async (name: string) => {
    if (process.env.EVIDENCE_PATH)
      await page.screenshot({ path: join(process.env.EVIDENCE_PATH, name + '.png') })
  }
  try {
    const [line] = await Promise.race([
      once(pipe, 'line'),
      once(child, 'exit').then(() => {
        throw Error('Service stopped before pairing')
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
    const modal = page.getByRole('dialog', { name: '插件市场' })
    await expect(modal.getByText('质性研究编码本')).toBeVisible()
    await click('GitHub 技能')
    await page.getByLabel('搜索 GitHub 技能').fill('codebook')
    await expect(modal.getByText('搜索本机')).toBeVisible()
    await expect(modal.getByText('检查链接')).toBeDisabled()
    await expect(modal.getByText('质性研究编码本')).toBeVisible()
    await expect(modal.getByText('人文文献研究')).toHaveCount(0)
    await shot('market-offline')
    await click('私人方法')
    await page.getByLabel('方法名称').fill('访谈时间线核对')
    await page.getByLabel('方法指导').fill('记录各时间节点的原句、限制和异议。')
    await click('预览私人方法')
    await page.getByLabel(/我已核对来源/).check()
    await click('确认安装到本项目')
    await expect(modal.getByText(/已停用/)).toBeVisible()
    await click('启用')
    await expect(modal.locator('.market-heading').getByText(/已启用/)).toBeVisible()
    await shot('market-private')
    await page.keyboard.press('Escape')
    await click('共读与研究')
    await click('打开六页示例')
    await click('第 4 页')
    const paper = page.locator('.desk-leaf p[tabindex]')
    await expect(paper).toContainText('十有其九')
    const select = async (text: string) =>
      paper.evaluate((p, term) => {
        const node = p.firstChild!,
          at = node.textContent!.indexOf(term)
        if (at < 0) throw Error('No excerpt')
        const r = document.createRange()
        r.setStart(node, at)
        r.setEnd(node, at + term.length)
        const selected = window.getSelection()!
        selected.removeAllRanges()
        selected.addRange(r)
        p.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
      }, text)
    await page.locator('.reading-passage summary').click()
    await select('十有其九')
    await click('设为跨页起点')
    await click('第 5 页')
    await expect(paper).toContainText('外来流民')
    await select('不入领粮名册')
    await page.getByLabel('划线批注').fill('跨页核对分母')
    const saved = page.waitForResponse(
      (r) => r.url().endsWith('/drafts') && r.request().postData()?.includes('passages:') === true,
    )
    await click('划到此处')
    await saved
    await expect(paper.locator('mark')).toContainText('外来流民')
    await page.reload()
    await expect(page.getByRole('button', { name: '回第 4 页' })).toHaveCount(0)
    const passage = page.locator('.reading-passage')
    await expect(passage).toBeVisible()
    await passage.locator('summary').click()
    await expect(passage).toContainText('跨页核对分母')
    await click('回第 4 页')
    await expect(paper.locator('mark')).toContainText('十有其九')
    await shot('cross-page')
    await page.getByText('目录与纸面页码').first().click()
    await expect(page.locator('.reading-contents button')).toHaveCount(6)
    await page.locator('.reading-contents button').nth(4).click()
    await expect(paper).toContainText('外来流民')
    expect(errors).toEqual([])
  } finally {
    if (child.exitCode === null) {
      const closed = once(child, 'close')
      child.stdin.end('\n')
      await closed
    }
    pipe.close()
  }
})

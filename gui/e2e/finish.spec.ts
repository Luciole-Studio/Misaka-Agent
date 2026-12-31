import { expect, test } from '@playwright/test'

const preview = process.env.MISAKA_TEST_URL || 'http://127.0.0.1:4191/?preview=1'

function luminance(hex: string) {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const channel = parseInt(hex.slice(i, i + 2), 16) / 255
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
function ratio(a: string, b: string) {
  const x = luminance(a),
    y = luminance(b)
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
}

test('UI fonts are local, cover all three languages and remain legible at narrow widths', async ({
  page,
}) => {
  const remoteFonts: string[] = []
  const local = preview.startsWith('file:') ? 'file:' : new URL(preview).origin + '/'
  page.on('request', (r) => {
    if (r.resourceType() === 'font' && !r.url().startsWith('data:') && !r.url().startsWith(local))
      remoteFonts.push(r.url())
  })
  await page.goto(preview)
  const head = page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })
  await expect(head).toBeVisible()
  const fonts = await page.evaluate(async () => {
    const loaded = await Promise.all([
      document.fonts.load('550 30px "Geist Variable"', 'Misaka'),
      document.fonts.load('500 14px "Noto Sans SC Variable"', '研究原文'),
      document.fonts.load('500 14px "Noto Sans JP Variable"', 'ひらがな漢字'),
    ])
    await document.fonts.ready
    return loaded.map((f) => f.length)
  })
  expect(fonts.every((n) => n > 0)).toBe(true)
  expect(
    await page.evaluate(() =>
      [...document.fonts].some((f) => f.family === 'Noto Sans JP Variable' && f.status === 'loaded'),
    ),
  ).toBe(true)
  expect(remoteFonts).toEqual([])
  await page.getByRole('button', { name: '展开侧栏', exact: true }).click()
  await page.locator('.samples summary').click()
  for (const group of ['.side-brand', '.navfoot', '.label', '.composer-bar', '.top']) {
    await expect(page.locator(group).first()).toHaveCSS('display', 'flex')
  }
  expect(
    await page
      .locator('.samples .navrow')
      .first()
      .evaluate((el) => parseFloat(getComputedStyle(el).fontSize)),
  ).toBeGreaterThanOrEqual(13)
  expect(
    await page
      .locator('.project-switcher-btn svg')
      .first()
      .evaluate((el) => el.getBoundingClientRect().width),
  ).toBeGreaterThanOrEqual(16)
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await page.getByRole('button', { name: '舒适', exact: true }).click()
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: '收起侧栏', exact: true }).click()
  for (const width of [390, 820, 1024, 1366]) {
    await page.setViewportSize({ width, height: 710 })
    expect(await page.locator('.mode').evaluate((el) => el.clientHeight)).toBeLessThanOrEqual(38)
    const edges = await page
      .locator('.composer-bar')
      .evaluate((el) => [...el.children].map((c) => c.getBoundingClientRect()).map((r) => [r.left, r.right]))
    expect(edges.every(([l, r], i) => l >= 0 && r <= width && (!i || l >= edges[i - 1][1] - 1))).toBe(true)
  }
})

test('eight palettes preserve readable text and controls', async ({ page }) => {
  await page.goto(preview)
  await page.getByRole('button', { name: '设置', exact: true }).click()
  const dialog = page.getByRole('dialog')
  for (const brightness of ['深色', '浅色']) {
    await dialog.getByRole('button', { name: brightness, exact: true }).click()
    for (const family of ['经典默认', '天空', '羊皮纸', '森林绿']) {
      await dialog.getByRole('button', { name: family, exact: true }).click()
      const colors = await page.evaluate(() => {
        const s = document.documentElement.style
        return Object.fromEntries(
          Array.from(s)
            .filter((k) => k.startsWith('--'))
            .map((k) => [k.slice(2), s.getPropertyValue(k).trim()]),
        )
      })
      for (const [a, b, min] of [
        ['text-main', 'surface-0', 10],
        ['muted', 'surface-0', 4.5],
        ['dim', 'surface-1', 4.5],
        ['accent', 'on-accent', 4.5],
        ['accent-soft', 'surface-1', 4.5],
        ['focus-ring', 'surface-0', 3],
      ] as const) {
        expect
          .soft(ratio(colors[a], colors[b]), [brightness, family, a, b].join(' '))
          .toBeGreaterThanOrEqual(min)
      }
    }
  }
})

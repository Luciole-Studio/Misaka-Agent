// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { DesktopUpdates } from './DesktopUpdates'

vi.mock('./recovery', () => ({ flushState: vi.fn().mockResolvedValue(undefined) }))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  delete window.misakaDesktop
})

const state = {
  current: '1.0.0',
  available: '1.1.0',
  channel: 'stable' as const,
  mode: 'daily' as const,
  phase: 'available' as const,
  checked: 1,
  network: true,
  verified: true,
  bytes: 100,
  received: 0,
}

it.each([
  [
    'zh-CN',
    '桌面应用更新',
    '可下载新版本',
    '下载并校验',
    '下载已核对。请保存所有窗口的修改，完成研究后再安装。',
    '退出并安装',
  ],
  [
    'en',
    'Desktop updates',
    'Available',
    'Download and verify',
    'Verified. Save changes in every window and finish active research before installing.',
    'Quit and install',
  ],
  [
    'ja',
    'デスクトップの更新',
    '更新可能',
    'ダウンロードして検証',
    '検証済みです。すべての変更を保存し、研究の終了後にインストールしてください。',
    '終了してインストール',
  ],
] as const)(
  'renders update download, verification and install controls in %s',
  async (language, heading, available, download, ready, install) => {
    const updates = vi.fn().mockImplementation(async (action: string) => {
      if (action === 'download') return { ...state, phase: 'ready' }
      if (action === 'install') return { ...state, phase: 'ready' }
      return state
    })
    window.misakaDesktop = { updates } as unknown as Window['misakaDesktop']
    render(<DesktopUpdates locale={language} />)
    expect(await screen.findByRole('heading', { name: heading })).toBeTruthy()
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain(available))
    fireEvent.click(screen.getByRole('button', { name: download }))
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain(ready))
    expect(updates).toHaveBeenCalledWith('download', undefined)
    fireEvent.click(screen.getByRole('button', { name: install }))
    await waitFor(() => expect(updates).toHaveBeenCalledWith('install', undefined))
  },
)

it.each([
  ['zh-CN', '桌面应用更新', '检查、下载或校验未通过。现有版本不变。'],
  ['en', 'Desktop updates', 'Check, download or verification failed. Current version preserved.'],
  ['ja', 'デスクトップの更新', '確認、取得または検証に失敗しました。現行版は維持されます。'],
] as const)('renders update failure recovery copy in %s', async (language, heading, failure) => {
  const updates = vi.fn().mockResolvedValue({ ...state, phase: 'failed' })
  window.misakaDesktop = { updates } as unknown as Window['misakaDesktop']
  render(<DesktopUpdates locale={language} />)
  expect(await screen.findByRole('heading', { name: heading })).toBeTruthy()
  await waitFor(() => expect(screen.getByRole('status').textContent).toContain(failure))
})

it.each([
  ['zh-CN', '检查桌面更新', '更新操作未完成，请先核对草稿保存状态与运行中的研究。'],
  ['en', 'Check for updates', 'Update not completed. Check saved drafts and active research.'],
  ['ja', '更新を確認', '更新できません。下書きの保存状態と実行中の研究を確認してください。'],
] as const)('renders interrupted update recovery copy in %s', async (language, check, recovery) => {
  const updates = vi.fn().mockImplementation(async (action: string) => {
    if (action === 'check') throw new Error('failed')
    return { ...state, phase: 'current' }
  })
  window.misakaDesktop = { updates } as unknown as Window['misakaDesktop']
  render(<DesktopUpdates locale={language} />)
  fireEvent.click(await screen.findByRole('button', { name: check }))
  expect((await screen.findByRole('alert')).textContent).toBe(recovery)
})

it.each([
  ['zh-CN', '更新源为 Misaka Desktop 的 GitHub 发行页。', '查看发行说明'],
  ['en', 'Checks Misaka Desktop releases on GitHub.', 'Release notes'],
  ['ja', 'GitHub の Misaka Desktop リリースを確認します。', 'リリースノート'],
] as const)('renders update source and release notes in %s', async (language, source, releaseNotes) => {
  const updates = vi.fn().mockResolvedValue({ ...state, phase: 'idle' })
  window.misakaDesktop = { updates } as unknown as Window['misakaDesktop']
  render(<DesktopUpdates locale={language} />)
  expect(
    await screen.findByRole('heading', {
      name: language === 'en' ? 'Desktop updates' : language === 'ja' ? 'デスクトップの更新' : '桌面应用更新',
    }),
  ).toBeTruthy()
  await waitFor(() => expect(screen.getByRole('status').textContent).toContain(source))
  expect(screen.getByRole('button', { name: releaseNotes })).toBeTruthy()
})

it('switches update copy when the locale prop changes', async () => {
  const updates = vi.fn().mockResolvedValue({ ...state, phase: 'failed' })
  window.misakaDesktop = { updates } as unknown as Window['misakaDesktop']
  const { rerender } = render(<DesktopUpdates locale="en" />)
  expect(await screen.findByRole('heading', { name: 'Desktop updates' })).toBeTruthy()
  await waitFor(() =>
    expect(screen.getByRole('status').textContent).toContain(
      'Check, download or verification failed. Current version preserved.',
    ),
  )
  rerender(<DesktopUpdates locale="ja" />)
  expect(screen.getByRole('heading', { name: 'デスクトップの更新' })).toBeTruthy()
  expect(screen.getByRole('status').textContent).toContain(
    '確認、取得または検証に失敗しました。現行版は維持されます。',
  )
})

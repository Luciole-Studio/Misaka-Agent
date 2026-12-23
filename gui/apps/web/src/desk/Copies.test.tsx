// @vitest-environment jsdom
import { afterEach, it, expect, vi } from 'vitest'
import { useState } from 'react'
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { api, cache } from '../api'
import { chooseLanguage } from '../locale'
import { PrivateCopies, useCopy, VersionChanges } from './Copies'

function Editor() {
  const [draft, change] = useCopy('writing:abc', '')
  return <textarea aria-label="底稿" value={draft} onChange={(e) => change(e.target.value)} />
}
function App() {
  const [on, open] = useState(true)
  return (
    <QueryClientProvider client={cache}>
      <button onClick={() => open(!on)}>切换</button>
      {on && (
        <PrivateCopies w="workspace" enabled>
          <Editor />
        </PrivateCopies>
      )}
    </QueryClientProvider>
  )
}
afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
})

it('shows differing manuscript lines and confirms both copies are durable', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({})
  vi.spyOn(api, 'post')
    .mockResolvedValueOnce({
      revision: 1,
      conflict: true,
      value: JSON.stringify('共同标题\n另一窗口内容\n相同附录'),
      retained: {
        'saved:writing:abc:1': { revision: 1, value: JSON.stringify('共同标题\n本窗口内容\n相同附录') },
        'saved:writing:abc:2': { revision: 1, value: JSON.stringify('共同标题\n另一窗口内容\n相同附录') },
      },
    })
    .mockResolvedValueOnce({ revision: 2, conflict: false, value: '"本窗口内容"' })
  render(<App />)
  fireEvent.change(await screen.findByLabelText('底稿'), {
    target: { value: '共同标题\n本窗口内容\n相同附录' },
  })
  await screen.findByText(/已分别保留两份稿件/)
  expect(screen.getByText('另一窗口内容')).toBeTruthy()
  expect(screen.getByText('本窗口内容')).toBeTruthy()
  fireEvent.click(screen.getByText('用我的修改替换暂存'))
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
})
it('preserves a conflicting working copy through navigation and only overwrites on explicit choice', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({})
  const save = vi
    .spyOn(api, 'post')
    .mockResolvedValueOnce({ revision: 2, value: '"外窗版本"', conflict: true })
    .mockResolvedValueOnce({ revision: 3, value: '"本窗修改"', conflict: false })
  render(<App />)
  fireEvent.change(await screen.findByLabelText('底稿'), { target: { value: '本窗修改' } })
  await screen.findByText(/另一窗口已更改/)
  fireEvent.click(screen.getByText('切换'))
  fireEvent.click(screen.getByText('切换'))
  expect(((await screen.findByLabelText('底稿')) as HTMLTextAreaElement).value).toBe('本窗修改')
  expect(save).toHaveBeenCalledTimes(1)
  fireEvent.click(await screen.findByText('用我的修改替换暂存'))
  await waitFor(() =>
    expect(save).toHaveBeenLastCalledWith('/workspaces/workspace/drafts', {
      slot: 'writing:abc',
      base: 2,
      value: '"本窗修改"',
    }),
  )
})
it('does not store suspect credentials and resumes on the next safe edit', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({})
  const save = vi.spyOn(api, 'post').mockResolvedValue({ revision: 1, value: '"读者修改"', conflict: false })
  render(<App />)
  fireEvent.change(await screen.findByLabelText('底稿'), { target: { value: 'apiKey=test-only' } })
  await screen.findByText(/可能含有密钥，移除/)
  expect(save).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('底稿'), { target: { value: '读者修改' } })
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
})

it.each([
  [
    'zh-CN',
    '与上一版对照',
    '修改前',
    '修改后',
    '只看稿件差异',
    '另一份稿件',
    '本窗口修改',
    '（空）',
    '正文相同，请对照核对意见和所选版本。',
  ],
  [
    'en',
    'Compare with previous version',
    'Before',
    'After',
    'Manuscript differences only',
    'Other manuscript',
    'Changes in this window',
    '(empty)',
    'The text is identical. Compare the review notes and selected version.',
  ],
  [
    'ja',
    '前の版と比較',
    '変更前',
    '変更後',
    '原稿の差分のみ',
    'もう一方の原稿',
    'このウィンドウの変更',
    '（空）',
    '本文は同一です。確認内容と選択した版を対照してください。',
  ],
] as const)(
  'renders version and conflict comparisons in %s without changing manuscript text',
  (language, compare, beforeLabel, afterLabel, onlyDiff, other, windowChanges, empty, identical) => {
    chooseLanguage(language)
    const view = render(
      <VersionChanges before={'共同标题\n旧内容\n相同附录'} after={'共同标题\n新内容\n相同附录'} />,
    )
    expect(screen.getByText(compare)).toBeTruthy()
    expect(screen.getByText(beforeLabel)).toBeTruthy()
    expect(screen.getByText(afterLabel)).toBeTruthy()
    expect(screen.getByText('旧内容')).toBeTruthy()
    expect(screen.getByText('新内容')).toBeTruthy()
    view.unmount()

    const conflict = render(<VersionChanges before="" after="仅本窗" conflict />)
    expect(screen.getByText(onlyDiff)).toBeTruthy()
    expect(screen.getByText(other)).toBeTruthy()
    expect(screen.getByText(windowChanges)).toBeTruthy()
    expect(screen.getByText(empty)).toBeTruthy()
    expect(screen.getByText('仅本窗')).toBeTruthy()
    conflict.unmount()

    render(<VersionChanges before="相同正文" after="相同正文" conflict />)
    expect(screen.getByText(identical)).toBeTruthy()
  },
)

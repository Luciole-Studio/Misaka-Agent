// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache } from './api'
import { chooseLanguage } from './locale'
import type { Catalog } from './Marketplace'
import { SkillDiscovery, type Discovery } from './SkillDiscovery'

const entry = {
  id: 'skill-1',
  repo: 'org/repo',
  folder: '',
  title: 'Interview method',
  category: 'History',
  result: 'Check interview timelines',
  location: 'https://github.com/org/repo',
  license: 'MIT',
  cached: 'v1.0.0',
}
const discovery: Discovery = {
  online: true,
  entries: [entry],
  settings: { enabled: true, hidden: [], interests: [] },
  remoteCount: 2,
}
const data: Catalog = { revision: 0, history: [], catalog: [], installed: {} }
const release = {
  ...entry,
  version: 'v1.0.0',
  author: 'Author',
  digest: 'digest-1',
  source: 'github' as const,
  requires: [],
  blocked: [],
  findings: [],
  files: ['SKILL.md'],
  texts: { 'SKILL.md': 'Method instructions' },
}
const wrap = (children: React.ReactNode) => (
  <QueryClientProvider client={cache}>{children}</QueryClientProvider>
)
const feed = (recommendations = discovery) => ({
  recommendations,
  error: '',
  busy: false,
  sync: vi.fn(async () => {}),
})

afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  chooseLanguage('zh-CN')
  vi.restoreAllMocks()
})

it('updates skill search labels when the language changes', () => {
  const currentFeed = feed()
  const view = () =>
    wrap(
      <SkillDiscovery
        w="project"
        path="/workspaces/project/market"
        data={data}
        tab="github"
        tabLabel="GitHub"
        feed={currentFeed}
        onSelect={vi.fn()}
      />,
    )
  chooseLanguage('zh-CN')
  const { rerender } = render(view())
  expect(screen.getByLabelText('搜索 GitHub 技能')).toBeTruthy()
  chooseLanguage('en')
  rerender(view())
  expect(screen.getByLabelText('Search GitHub skills')).toBeTruthy()
  chooseLanguage('ja')
  rerender(view())
  expect(screen.getByLabelText('GitHubのスキルを検索')).toBeTruthy()
})

it.each([
  ['zh-CN', '搜索 GitHub 技能', '搜索方法、学科，或粘贴 GitHub 链接', '搜索 GitHub', '查看方法与依赖'],
  [
    'en',
    'Search GitHub skills',
    'Search methods, disciplines, or paste a GitHub link',
    'Search GitHub',
    'View method and dependencies',
  ],
  [
    'ja',
    'GitHubのスキルを検索',
    '手法・分野を検索、またはGitHubのリンクを貼り付け',
    'GitHubを検索',
    '手法と依存関係を表示',
  ],
] as const)(
  'searches skills without changing the request payload in %s',
  async (language, label, placeholder, submit, view) => {
    chooseLanguage(language)
    const post = vi.spyOn(api, 'post').mockResolvedValue(discovery)
    render(
      wrap(
        <SkillDiscovery
          w="project"
          path="/workspaces/project/market"
          data={data}
          tab="github"
          tabLabel="GitHub"
          feed={feed()}
          onSelect={vi.fn()}
        />,
      ),
    )
    const input = screen.getByLabelText(label)
    expect(input.getAttribute('placeholder')).toBe(placeholder)
    expect(screen.getByRole('button', { name: view })).toBeTruthy()
    fireEvent.change(input, { target: { value: 'history' } })
    fireEvent.submit(input.closest('form')!)
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/workspaces/project/market/search', {
        query: 'history',
        online: true,
      }),
    )
    expect(screen.getByRole('button', { name: submit })).toBeTruthy()
  },
)

it.each([
  ['zh-CN', '查看方法与依赖', '文字检查通过。请核对指令、依赖、许可和适用范围。', '确认安装到本项目'],
  [
    'en',
    'View method and dependencies',
    'Text checks passed. Review the instructions, dependencies, license and scope.',
    'Confirm installation to this project',
  ],
  [
    'ja',
    '手法と依存関係を表示',
    '文字チェックに合格しました。指示、依存関係、ライセンス、適用範囲を確認してください。',
    'このプロジェクトへのインストールを確認',
  ],
] as const)(
  'previews and installs the same reviewed revision in %s',
  async (language, view, checked, install) => {
    chooseLanguage(language)
    const installed: Catalog = {
      ...data,
      revision: 1,
      installed: { 'skill-1': { version: 'v1.0.0', digest: 'digest-1', enabled: false, role: '' } },
    }
    const post = vi.spyOn(api, 'post').mockResolvedValueOnce(release).mockResolvedValueOnce(installed)
    const onSelect = vi.fn()
    render(
      wrap(
        <SkillDiscovery
          w="project"
          path="/workspaces/project/market"
          data={data}
          tab="github"
          tabLabel="GitHub"
          feed={feed()}
          onSelect={onSelect}
        />,
      ),
    )
    fireEvent.click(screen.getByRole('button', { name: view }))
    expect(await screen.findByText(checked)).toBeTruthy()
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: install }))
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith('skill-1'))
    expect(post).toHaveBeenLastCalledWith('/workspaces/project/market/install', {
      id: 'skill-1',
      revision: 0,
      action: 'install',
      reviewed: true,
      version: 'v1.0.0',
      digest: 'digest-1',
    })
  },
)

it.each([
  [
    'zh-CN',
    '从工作中整理私人方法',
    '例如，核对访谈中的时间线',
    '读项目原文',
    '分别核读原文，独立记录解释及疑点。',
  ],
  [
    'en',
    'Create a private method from your work',
    'e.g., verify the timeline in interviews',
    'Read project sources',
    'Read the sources independently and record interpretations and open questions.',
  ],
  [
    'ja',
    '作業から私的な手法を作成',
    '例：インタビューの時系列を確認',
    'プロジェクトの原文を読む',
    '原文をそれぞれ独立に読み、解釈と疑問を記録する。',
  ],
] as const)(
  'builds a private method from translated study steps in %s',
  async (language, heading, placeholder, tool, step) => {
    chooseLanguage(language)
    vi.spyOn(api, 'get').mockResolvedValue({
      runs: [
        {
          id: 'study-1',
          question: 'Study',
          status: 'done',
          practice: false,
          versions: [{}],
          stages: [{ kind: 'cold' }],
        },
      ],
    })
    render(
      wrap(
        <SkillDiscovery
          w="project"
          path="/workspaces/project/market"
          data={data}
          tab="personal"
          tabLabel="Personal"
          feed={feed({ ...discovery, online: false, entries: [] })}
          onSelect={vi.fn()}
        />,
      ),
    )
    expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
    expect(screen.getByPlaceholderText(placeholder)).toBeTruthy()
    expect(screen.getByLabelText(tool)).toBeTruthy()
    await screen.findByRole('option', { name: 'Study' })
    const select = screen.getByLabelText(
      language === 'zh-CN'
        ? '参考项目内的研究'
        : language === 'en'
          ? 'Use a study from this project'
          : 'プロジェクト内の調査を参考にする',
    ) as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'study-1' } })
    expect(select.value).toBe('study-1')
    const guide = screen.getByLabelText(
      language === 'zh-CN' ? '方法指导' : language === 'en' ? 'Instructions' : '手順',
    ) as HTMLTextAreaElement
    await waitFor(() => expect(guide.value).toContain(step))
  },
)

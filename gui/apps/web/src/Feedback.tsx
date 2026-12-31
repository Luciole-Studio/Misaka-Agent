import { useEffect, useState } from 'react'
import { MessageCircleQuestion } from 'lucide-react'
import { api, err, id, refresh, url, useGet } from './api'
import { Dialog } from './Panels'
import { GitHubLogin, useGitHub } from './GitHubLogin'
import { tr, useLocale } from './locale'
type Issue = {
  title: string
  number: number
  url: string
  state: string
  updated: number
  unread: boolean
  comments: { id: number; author: string; text: string }[]
}
type Draft = {
  public: { title: string; body: string }
  repo: string
  confirmation: string
  matches: { title: string; url: string }[]
  warning: string
}
type Reply = { number?: number; state: 'open' | 'closed' | 'rejected' | 'unknown' | 'unrecorded' }
export type FeedbackFields = {
  kind: string
  category: string
  title: string
  steps: string
  actual: string
  expected: string
}
const endpoint = (w: string) => '/workspaces/' + url(w) + '/feedback'
function useIssues(w: string) {
  return useGet<{ items: Issue[]; repo: string }>(endpoint(w), !!w)
}
export function FeedbackButton({ w, open, allowed }: { w: string; open: () => void; allowed: boolean }) {
  const items = useIssues(w).data?.items || []
  const unread = items.filter((item) => item.unread).length
  const tracking = items.some((item) => item.number)
  useEffect(() => {
    if (!allowed || !tracking || !w) return
    const poll = () =>
      void api
        .post(endpoint(w), { action: 'refresh' })
        .then(() => refresh(endpoint(w)))
        .catch(() => {})
    poll()
    const timer = setInterval(poll, 1800000)
    return () => clearInterval(timer)
  }, [w, tracking, allowed])
  return (
    <button className="cmd-start" aria-label={tr('反馈与建议')} title={tr('反馈与建议')} onClick={open}>
      <MessageCircleQuestion size={17} />
      {unread > 0 && <b>{unread}</b>}
    </button>
  )
}
function localDraft(initial: string) {
  const text = initial.trim()
  const kind = /建议|希望|能否|追加して|提案|please add|suggest|feature request/i.test(text) ? 'idea' : 'bug'
  const category =
    (
      [
        ['install', /安装|升级|卸载|更新|アップデート|インストール|install|upgrade|update/i],
        ['models', /模型|授权|订阅|推理|接入|モデル|認証|model|chatgpt|api|subscription/i],
        ['writing', /稿件|正文|导出|导入稿|原稿|書き出し|export|word|docx/i],
        ['research', /研究|任务|证据|調査|タスク|research|evidence/i],
        ['reading', /阅读|原文|批注|文献|読書|資料|注釈|reading|highlight|pdf/i],
      ] as const
    ).find(([, pattern]) => pattern.test(text))?.[0] ?? (text ? 'other' : 'reading')
  const title = Array.from(text.split(/[\r\n。！？!?]/u)[0].trim() || text)
    .slice(0, 80)
    .join('')
  return { kind, category, title, steps: '', actual: text.slice(0, 2000), expected: '' }
}
export function Feedback({
  w,
  close,
  initial = '',
  initialFields,
  inline = false,
}: {
  w: string
  close: () => void
  initial?: string
  initialFields?: Partial<FeedbackFields>
  inline?: boolean
}) {
  useLocale()
  const path = endpoint(w)
  const issues = useIssues(w)
  const accounts = useGitHub(w).data?.accounts || []
  const [account, choose] = useState('')
  const [form, set] = useState<FeedbackFields>(() => {
    const local = localDraft(initial)
    return {
      kind: initialFields?.kind ?? local.kind,
      category: initialFields?.category ?? local.category,
      title: initialFields?.title ?? local.title,
      steps: initialFields?.steps ?? local.steps,
      actual: initialFields?.actual ?? local.actual,
      expected: initialFields?.expected ?? local.expected,
    }
  })
  const [draft, show] = useState<Draft & { requestId: string; desktop: string; user: string }>()
  const [busy, wait] = useState(false),
    [problem, report] = useState('')
  const [uncertain, check] = useState(false)
  const unknown = tr(
    '发布结果待核对。已保留原文，请先检查 GitHub，勿重复提交。',
  )
  const rejected = tr(
    'GitHub 已拒绝这次提交。请检查权限、内容或用量限制，修改后重新预览。',
  )
  const user = account || accounts[0] || ''
  async function run(action: string, number?: number) {
    if (busy) return
    wait(true)
    report('')
    try {
      if (action === 'draft') {
        check(false)
        const status = (await window.misakaDesktop?.updates?.('status')) as { current?: string } | undefined
        const requestId = id(),
          desktop = status?.current || ''
        const res = await api.post<Draft>(path, { action, requestId, account: user, desktop, ...form })
        show({ ...res, requestId, desktop, user })
      } else if ((action === 'publish' || action === 'receipt') && draft && user === draft.user) {
        const packet = {
          requestId: draft.requestId,
          confirmation: draft.confirmation,
          desktop: draft.desktop,
          account: user,
          ...form,
        }
        let res: Reply
        try {
          res = await api.post<Reply>(path, { action, ...packet })
        } catch (e) {
          check(true)
          if (action === 'receipt') {
            report(unknown)
            return
          }
          try {
            res = await api.post<Reply>(path, { action: 'receipt', ...packet })
          } catch {
            report(unknown)
            return
          }
          if (res.state === 'unrecorded') {
            report(err(e))
            check(false)
            return
          }
        }
        if (res.number) {
          report(tr('已发布 #{number}').replace('{number}', String(res.number)))
          check(false)
          show(undefined)
          set({ ...form, title: '', actual: '', steps: '', expected: '' })
        } else if (res.state === 'rejected') {
          check(false)
          report(rejected)
          show(undefined)
        } else {
          check(true)
          report(unknown)
        }
      } else await api.post(path, { action, number })
    } catch (e) {
      report(err(e))
    } finally {
      await refresh(path)
      wait(false)
    }
  }
  const content = (
    <div className="issue-form">
        <p>
          {tr('公开仓库')} · {issues.data?.repo} ·{' '}
          {tr('查重只发预设分类。请勿填写私人材料或凭据。')}
        </p>
        {initial.trim() && (
          <p className="hint">
            {tr('已从输入框在本机起草，请核对并删去私人内容。预览并确认前不会上传正文。')}
            {initial.trim().length > 2000 && tr('仅带入前 2,000 个字符。')}
          </p>
        )}
        <GitHubLogin w={w} />
        {accounts.length > 0 && (
          <select
            value={user}
            aria-label={tr('反馈账户')}
            onChange={(e) => {
              choose(e.target.value)
              show(undefined)
            }}
          >
            {accounts.map((a) => (
              <option key={a}>{a}</option>
            ))}
          </select>
        )}
        {!draft ? (
          <fieldset disabled={busy}>
            <div className="desk-line">
              <select
                aria-label={tr('反馈类型')}
                value={form.kind}
                onChange={(e) => set({ ...form, kind: e.target.value })}
              >
                <option value="bug">{tr('问题')}</option>
                <option value="idea">{tr('改进建议')}</option>
              </select>
              <select
                aria-label={tr('反馈分类')}
                value={form.category}
                onChange={(e) => set({ ...form, category: e.target.value })}
              >
                {Object.entries({
                  reading: tr('阅读'),
                  models: tr('模型'),
                  writing: tr('稿件'),
                  research: tr('研究'),
                  install: tr('安装'),
                  other: tr('工作台'),
                }).map(([key, v]) => (
                  <option key={key} value={key}>
                    {v}
                  </option>
                ))}
              </select>
            </div>
            {(['title', 'steps', 'actual', 'expected'] as const).map((k, i) => (
              <label key={k}>
                {[tr('标题'), tr('复现步骤'), tr('实际表现'), tr('预期效果')][i]}
                <textarea
                  rows={i ? 2 : 1}
                  maxLength={i ? 2000 : 160}
                  value={form[k]}
                  onChange={(e) => set({ ...form, [k]: e.target.value })}
                />
              </label>
            ))}
            <button className="primary" disabled={!form.title.trim()} onClick={() => run('draft')}>
              {tr('查重并预览公开内容')}
            </button>
          </fieldset>
        ) : (
          <section>
            <p>{draft.warning}</p>
            {draft.matches.map((m) => (
              <a key={m.url} target="_blank" rel="noreferrer" href={m.url}>
                {m.title}
              </a>
            ))}
            <h3>{draft.public.title}</h3>
            <pre>{draft.public.body}</pre>
            <p>
              {tr('将公开发布到')} {draft.repo}
              {user ? ' · @' + user : ' · ' + tr('请登录并重新预览')}
            </p>
            <div className="foot">
              <button className="secondary" disabled={busy} onClick={() => show(undefined)}>
                {tr('返回修改')}
              </button>
              <button
                className="primary"
                disabled={busy || (!uncertain && !accounts.includes(user)) || user !== draft.user}
                onClick={() => run(uncertain ? 'receipt' : 'publish')}
              >
                {uncertain ? tr('只查提交回执') : tr('确认公开发布 Issue')}
              </button>
            </div>
          </section>
        )}
        {problem && <p role="status">{problem}</p>}
        {issues.data?.items.map((issue, i) => (
          <details
            key={i}
            onToggle={(e) => {
              if (e.currentTarget.open && issue.unread) void run('seen', issue.number)
            }}
          >
            <summary>
              {issue.unread ? '● ' : ''}
              {issue.number
                ? '#' + issue.number
                : issue.state === 'rejected'
                  ? tr('提交已拒绝')
                  : tr('发布结果未知')}{' '}
              · {issue.title} · {issue.state}
            </summary>
            <small>
              {tr('上次检查')} · {new Date(issue.updated * 1000).toLocaleString()}
            </small>
            <a href={issue.url} rel="noreferrer" target="_blank">
              GitHub
            </a>
            {issue.number && (
              <button className="text-btn" onClick={() => run('refresh', issue.number)}>
                {tr('检查回复')}
              </button>
            )}
            {issue.comments.map((c) => (
              <div key={c.id}>
                <b>@{c.author}</b>
                <pre>{c.text}</pre>
              </div>
            ))}
          </details>
        ))}
      </div>
  )
  return inline ? (
    <div className="drawer-stack">{content}</div>
  ) : (
    <Dialog title={tr('反馈与建议')} close={close} wide>
      {content}
    </Dialog>
  )
}

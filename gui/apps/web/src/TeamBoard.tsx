import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ClipboardList, MessageCircle, RefreshCw } from 'lucide-react'
import { Dialog } from './Panels'
import { api, cache, err, id, modelLabel, refresh, url, type Generation, type Setup } from './api'
import { GenerationFields, generationIssue, profileText } from './GenerationControls'
import { tr, useLocale } from './locale'
import './team-board.css'

type Card = {
  id: string
  member: string
  model?: string
  title: string
  body: string
  needs: string[]
  status: string
  version: number
  feedback?: string
  dependency: string
}
type Turn = {
  id: string
  member: string
  model: string
  taskId?: string
  text: string
  reply?: string
  status: string
  started: number
  tokens?: number
}
type Snapshot = { tasks: Card[]; turns: Turn[]; busy: boolean }
type Request = {
  member: string
  taskId?: string
  requestId: string
  carry: boolean
  text: string
  model?: string
  generationSettings?: Generation
}
type Preview = {
  member: string
  model: string
  config: { endpoint: string; contextWindow?: number; maxOutput?: number; reasoning?: string }
  text: string
  prompt: string
  approval: string
}
type Mode = 'task' | 'sister'
type Props = {
  w: string
  setup: Setup
  initial?: Mode
  member?: string
  question?: string
  title?: string
  taskId?: string
  model?: string
  generationSettings?: Generation
  close: () => void
}

const states: Record<string, string> = {
  ready: '可指派',
  todo: '等待前置任务',
  running: '正在处理',
  done: '已通过',
  completed: '已回复',
  review: '等我审阅',
  stopped: '已停止',
  unknown: '结果未知，未自动重发',
  unsent: '未发出',
  incomplete: '回复不完整',
}
export function TeamBoard({
  w,
  setup,
  initial = 'task',
  member,
  question = '',
  title = '',
  taskId,
  model: seedModel,
  generationSettings: seedGeneration,
  close,
}: Props) {
  const language = useLocale()
  const status = (s: string) => tr(states[s] ?? s)
  const path = '/workspaces/' + url(w) + '/team'
  const { data, error, refetch } = useQuery<Snapshot>({
    queryKey: [path],
    queryFn: ({ signal }) => api.get<Snapshot>(path, signal),
    refetchInterval: (q) => (q.state.data?.busy ? 1000 : 10000),
  })
  const [tab, setTab] = useState<Mode>(initial)
  const seedMember = member || setup.sisters[0] || ''
  const [recipient, pick] = useState(seedMember)
  const [drafts, write] = useState<Record<string, string>>({ [initial + ':' + recipient]: question })
  const [titles, label] = useState<Record<string, string>>({ [recipient]: title })
  const [models, chooseModel] = useState<Record<string, string>>(
    seedMember && seedModel ? { [seedMember]: seedModel } : {},
  )
  const [generations, chooseGeneration] = useState<Record<string, Generation>>(
    seedMember && seedGeneration ? { [seedMember]: seedGeneration } : {},
  )
  const [actionOverrides, setActionOverrides] = useState<
    Record<string, { model?: boolean; generationSettings?: boolean }>
  >(
    seedMember && (seedModel || (seedGeneration && Object.keys(seedGeneration).length))
      ? {
          [seedMember]: {
            model: !!seedModel,
            generationSettings: !!seedGeneration && Object.keys(seedGeneration).length > 0,
          },
        }
      : {},
  )
  const [confirmSettings, setConfirmSettings] = useState(false)
  const [needs, requireCards] = useState<string[]>([])
  const [carry, keep] = useState(false)
  const [assignment, setAssignment] = useState(taskId || '')
  const [review, comment] = useState<Record<string, string>>({})
  const [busy, wait] = useState(false)
  const [problem, fail] = useState('')
  const [saved, setSaved] = useState('')
  const [plan, set] = useState<{ req: Request; preview: Preview }>()
  const key = tab + ':' + recipient
  const value = drafts[key] ?? ''
  const working = (name: string) => data?.turns.some((s) => s.member === name && s.status === 'running')
  const contacts = data?.turns.filter((s) => !s.taskId && s.member === recipient) ?? []
  const blocked = !setup.configured || setup.preferences?.localOnly
  const known = setup.sisters.includes(recipient)
  const project = setup.preferenceScopes?.project
  const savedModel = setup.sisterModels?.[recipient] || ''
  const model = models[recipient] ?? savedModel
  const savedGeneration = setup.preferences?.rolesGeneration?.[recipient] ?? {}
  const generation = generations[recipient] ?? savedGeneration
  const caps = setup.modelCapabilities?.[model]
  const inheritedGeneration = { ...setup.preferences?.generationSettings, ...savedGeneration }
  const settingsIssue = generationIssue(caps, { ...inheritedGeneration, ...generation })
  const settingsDirty = model !== savedModel || JSON.stringify(generation) !== JSON.stringify(savedGeneration)
  const override = actionOverrides[recipient]
  const explicitOverride = !!override
  const modelChoices = (setup.providers ?? [])
    .filter((provider) => provider.hasCredential)
    .flatMap((provider) => provider.models.map((name) => provider.id + '/' + name))
  function requestSettings(name: string) {
    const selectedModel = models[name] ?? setup.sisterModels?.[name] ?? ''
    const selectedGeneration = generations[name] ?? setup.preferences?.rolesGeneration?.[name] ?? {}
    const flags = actionOverrides[name]
    return {
      ...(flags?.model && selectedModel ? { model: selectedModel } : {}),
      ...(flags?.generationSettings ? { generationSettings: selectedGeneration } : {}),
    }
  }
  async function saveMemberSettings() {
    if (!project || !known || !settingsDirty || settingsIssue || busy) return
    wait(true)
    fail('')
    setSaved('')
    try {
      const roles = { ...project.values.roles, [recipient]: model }
      const rolesGeneration = { ...project.values.rolesGeneration }
      if (Object.keys(generation).length) rolesGeneration[recipient] = generation
      else delete rolesGeneration[recipient]
      const updated = await api.post<Setup>('/setup/preferences', {
        workspaceId: w,
        scope: 'project',
        revision: project.revision,
        values: { ...project.values, roles, rolesGeneration },
      })
      if (updated.preferenceScopes?.project.revision !== project.revision + 1)
        throw new Error(tr('设置已经变化，请重新检查。'))
      cache.setQueryData(['/setup?workspaceId=' + url(w)], updated)
      await refresh('/setup?workspaceId=' + url(w), '/setup')
      setSaved(
        tr('已保存成员模型与推理设置。'),
      )
      setConfirmSettings(false)
    } catch (e) {
      fail(err(e))
    } finally {
      wait(false)
    }
  }
  async function submit(body: object) {
    if (busy) return false
    wait(true)
    fail('')
    try {
      const result = await api.post<Snapshot>(path, body)
      await cache.cancelQueries({ queryKey: [path] })
      cache.setQueryData([path], result)
      return true
    } catch (e) {
      fail(err(e))
      void refetch()
      return false
    } finally {
      wait(false)
    }
  }
  async function preview(task?: Card) {
    if (busy) return
    const target = task ?? data?.tasks.find((item) => item.id === assignment)
    const req = {
      member: target?.member ?? recipient,
      taskId: target?.id,
      text: target ? '' : value,
      carry: !target && carry,
      requestId: id(),
      ...requestSettings(target?.member ?? recipient),
      ...(target?.model ? { model: target.model } : {}),
    }
    wait(true)
    fail('')
    set(undefined)
    try {
      set({ req, preview: await api.post<Preview>(path, { ...req, action: 'preview' }) })
    } catch (e) {
      fail(err(e))
    } finally {
      wait(false)
    }
  }
  async function send() {
    if (!plan) return
    const ok = await submit({ ...plan.req, action: 'execute', approval: plan.preview.approval })
    if (ok && !plan.req.taskId) write({ ...drafts, [key]: '' })
    set(undefined)
  }
  async function create() {
    const ok = await submit({
      action: 'create',
      requestId: id(),
      member: recipient,
      title: titles[recipient],
      body: value,
      needs,
      ...requestSettings(recipient),
    })
    if (ok) {
      label({ ...titles, [recipient]: '' })
      write({ ...drafts, [key]: '' })
      requireCards([])
    }
  }
  function record(turn: Turn) {
    return (
      <div key={turn.id} className="team-message">
        <small>
          {new Date(turn.started * 1000).toLocaleString(language)} · {turn.model.split('/').at(-1)} ·{' '}
          {status(turn.status)} · {turn.tokens ?? '?'} tokens
        </small>
        <p>{turn.text}</p>
        {turn.reply && <blockquote>{turn.reply}</blockquote>}
        {turn.status === 'running' && (
          <button
            className="secondary"
            disabled={busy}
            onClick={() => void submit({ action: 'stop', requestId: id(), target: turn.id })}
          >
            {tr('停止本次投递')}
          </button>
        )}
      </div>
    )
  }
  const board = tr('项目任务板')
  const messages = tr('单独联系')
  return (
    <Dialog title={tr('成员与任务')} close={close} wide>
      <div className="team-board">
        <div className="team-row">
          <button
            className="text-btn"
            aria-pressed={tab === 'task'}
            onClick={() => {
              setTab('task')
              set(undefined)
            }}
          >
            <ClipboardList size={16} />
            {board}
          </button>
          <button
            className="text-btn"
            aria-pressed={tab === 'sister'}
            onClick={() => {
              setTab('sister')
              set(undefined)
            }}
          >
            <MessageCircle size={16} />
            {messages}
          </button>
          <button className="icon" aria-label={tr('刷新任务')} onClick={() => void refetch()}>
            <RefreshCw size={15} />
          </button>
        </div>
        {error && <p role="alert">{err(error)}</p>}
        {problem && <p role="alert">{problem}</p>}
        {!setup.sisters.length && <p>{tr('在设置的成员与协作中添加成员后即可指派任务。')}</p>}
        {blocked && <p className="hint">{tr('请检查模型与隐私设置。仍可查阅任务和已有回复。')}</p>}
        {data && (
          <div className="team-grid">
            <fieldset disabled={busy}>
              <label>
                {tr('选择成员')}
                <select
                  aria-label={tr('选择成员')}
                  value={recipient}
                  onChange={(e) => {
                    pick(e.target.value)
                    keep(false)
                    set(undefined)
                    requireCards([])
                    setConfirmSettings(false)
                    setSaved('')
                  }}
                >
                  {!known && <option value={recipient}>—</option>}
                  {setup.sisters.map((name) => (
                    <option key={name} value={name}>
                      {name} · {setup.sisterModels?.[name]?.split('/').at(-1)}
                    </option>
                  ))}
                </select>
              </label>
              <details className="model-limits" open={settingsDirty}>
                <summary>
                  {tr('成员模型与推理')}
                </summary>
                <label>
                  {tr('成员模型')}
                  <select
                    aria-label={tr('成员模型')}
                    value={model}
                    onChange={(e) => {
                      chooseModel({ ...models, [recipient]: e.target.value })
                      setActionOverrides((prior) =>
                        prior[recipient]
                          ? { ...prior, [recipient]: { ...prior[recipient], model: true } }
                          : prior,
                      )
                      setConfirmSettings(false)
                      setSaved('')
                      set(undefined)
                    }}
                  >
                    <option value="">{tr('选择模型')}</option>
                    {model && !modelChoices.includes(model) && (
                      <option value={model} disabled>
                        {modelLabel(setup, model)} · {tr('不可用')}
                      </option>
                    )}
                    {modelChoices.map((ref) => (
                      <option key={ref} value={ref}>
                        {modelLabel(setup, ref)}
                      </option>
                    ))}
                  </select>
                </label>
                {caps ? (
                  <GenerationFields
                    caps={caps}
                    label={recipient + ' '}
                    value={generation}
                    inherited={inheritedGeneration}
                    onChange={(value) => {
                      chooseGeneration({ ...generations, [recipient]: value })
                      setActionOverrides((prior) =>
                        prior[recipient]
                          ? { ...prior, [recipient]: { ...prior[recipient], generationSettings: true } }
                          : prior,
                      )
                      setConfirmSettings(false)
                      setSaved('')
                      set(undefined)
                    }}
                  />
                ) : (
                  <p className="hint">
                    {tr('未取得模型能力，请刷新设置。')}
                  </p>
                )}
                {!project ? (
                  <p className="hint">
                    {tr('当前服务未提供项目偏好，无法保存成员覆盖。')}
                  </p>
                ) : (
                  <button
                    type="button"
                    className="secondary"
                    disabled={!known || !model || !settingsDirty || !!settingsIssue || busy || blocked}
                    onClick={() => {
                      if (!confirmSettings) setConfirmSettings(true)
                      else void saveMemberSettings()
                    }}
                  >
                    {confirmSettings ? tr('确认保存成员设置') : tr('保存成员设置')}
                  </button>
                )}
                {settingsDirty && (
                  <p className="hint">
                    {explicitOverride
                      ? tr('本次创建或指派会发送当前模型与推理覆盖；保存成员设置不会自动投递。')
                      : tr('模型与推理保存到本项目偏好；未保存前不会创建任务或预览投递。')}
                  </p>
                )}
                {saved && <p role="status">{saved}</p>}
              </details>
              <p className="hint">
                {tr('本次生效')} ·{' '}
                {model ? modelLabel(setup, model) : tr('沿用项目成员偏好')}
                {' · '}
                {profileText({ ...inheritedGeneration, ...generation })}
                {explicitOverride && ' · ' + tr('动作指定的模型与推理作为本次请求的顶层覆盖发送。')}
              </p>
              {tab === 'task' && (
                <label>
                  {tr('任务标题')}
                  <input
                    maxLength={180}
                    value={titles[recipient] || ''}
                    onChange={(e) => label({ ...titles, [recipient]: e.target.value })}
                  />
                </label>
              )}
              <label>
                {tab === 'task' ? tr('交给成员的要求') : tr('单独留言')}
                <textarea
                  rows={5}
                  maxLength={8000}
                  value={value}
                  onChange={(e) => {
                    write({ ...drafts, [key]: e.target.value })
                    set(undefined)
                  }}
                />
              </label>
              {tab === 'task' ? (
                <>
                  {data.tasks.length > 0 && (
                    <details>
                      <summary>
                        {tr('前置任务')} · {needs.length}
                      </summary>
                      {data.tasks.map((task) => (
                        <label className="team-choice" key={task.id}>
                          <input
                            type="checkbox"
                            checked={needs.includes(task.id)}
                            onChange={(e) =>
                              requireCards(
                                e.target.checked ? [...needs, task.id] : needs.filter((n) => n !== task.id),
                              )
                            }
                          />
                          {task.title} · {task.member}
                        </label>
                      ))}
                    </details>
                  )}
                  <p className="hint">
                    {tr('保存和完成前置任务都不会自动调用模型。确认投递时只发送任务要求与本卡修订意见。')}
                  </p>
                  <button
                    className="secondary"
                    disabled={
                      !known ||
                      !titles[recipient]?.trim() ||
                      needs.length > 30 ||
                      (settingsDirty && !explicitOverride) ||
                      (explicitOverride && blocked)
                    }
                    onClick={() => void create()}
                  >
                    {tr('保存任务卡')}
                  </button>
                </>
              ) : (
                <>
                  {data.tasks.length > 0 && (
                    <label>
                      {tr('关联任务')}
                      <select
                        aria-label={tr('关联任务')}
                        value={assignment}
                        onChange={(e) => {
                          setAssignment(e.target.value)
                          set(undefined)
                        }}
                      >
                        <option value="">{tr('不关联任务')}</option>
                        {data.tasks
                          .filter((task) => task.member === recipient)
                          .map((task) => (
                            <option key={task.id} value={task.id}>
                              {task.title} · {status(task.status)}
                            </option>
                          ))}
                      </select>
                    </label>
                  )}
                  {contacts.length > 0 && (
                    <label className="team-choice">
                      <input
                        checked={carry}
                        type="checkbox"
                        onChange={(e) => {
                          keep(e.target.checked)
                          set(undefined)
                        }}
                      />
                      {tr('附带本成员最近 4 轮以内的同模型对话')}
                    </label>
                  )}
                  <p className="hint">{tr('不附带项目文献、私注、其他成员消息或终端历史。')}</p>
                  <button
                    className="secondary"
                    disabled={
                      !known ||
                      !value.trim() ||
                      blocked ||
                      working(recipient) ||
                      (settingsDirty && !explicitOverride)
                    }
                    onClick={() => void preview()}
                  >
                    {tr('预览投递')}
                  </button>
                </>
              )}
              {plan && (
                <div className="team-preview">
                  <strong>
                    {plan.preview.member} · {plan.preview.model.split('/').at(-1)}
                  </strong>
                  <p>
                    {plan.preview.config.endpoint} · {profileText(plan.preview.config)} ·{' '}
                    {tr('最多 1 次调用')}
                  </p>
                  <p>{plan.preview.text}</p>
                  <details>
                    <summary>{tr('核对完整请求')}</summary>
                    <pre>{plan.preview.prompt}</pre>
                  </details>
                  <div className="team-row">
                    <button className="primary" disabled={blocked} onClick={() => void send()}>
                      {tr('确认投递一次')}
                    </button>
                    <button className="text-btn" onClick={() => set(undefined)}>
                      {tr('取消')}
                    </button>
                  </div>
                </div>
              )}
            </fieldset>
            <section aria-label={tab === 'task' ? board : messages}>
              {tab === 'task' ? (
                data.tasks.length ? (
                  data.tasks.map((task) => {
                    const items = data.turns.filter((s) => s.taskId === task.id)
                    return (
                      <article key={task.id}>
                        <div className="team-row">
                          <strong>{task.title}</strong>
                          <small>
                            {task.member}
                            {task.model ? ' · ' + modelLabel(setup, task.model) : ''} · {status(task.status)}
                          </small>
                        </div>
                        <p>{task.body}</p>
                        {task.needs.length > 0 && (
                          <small>
                            {tr('依赖')} ·{' '}
                            {task.needs
                              .map((n) => data.tasks.find((x) => x.id === n)?.title ?? n)
                              .join(' / ')}
                          </small>
                        )}
                        {task.feedback && <p>{task.feedback}</p>}
                        {items.slice(0, 1).map(record)}
                        {items.length > 1 && (
                          <details>
                            <summary>{tr('更早的回执')}</summary>
                            {items.slice(1).map(record)}
                          </details>
                        )}
                        {['ready', 'stopped'].includes(task.status) && (
                          <button
                            className="secondary"
                            disabled={
                              busy || blocked || working(task.member) || !setup.sisters.includes(task.member)
                            }
                            onClick={() => void preview(task)}
                          >
                            {tr('核对任务并指派')}
                          </button>
                        )}
                        {task.status === 'review' && (
                          <div>
                            <label>
                              {tr('请成员修改的内容')}
                              <textarea
                                rows={2}
                                maxLength={4000}
                                value={review[task.id] ?? ''}
                                onChange={(e) => comment({ ...review, [task.id]: e.target.value })}
                              />
                            </label>
                            <button
                              className="secondary"
                              disabled={busy}
                              onClick={() =>
                                void submit({
                                  action: 'review',
                                  requestId: id(),
                                  taskId: task.id,
                                  version: task.version,
                                  feedback: review[task.id] || '',
                                }).then((ok) => {
                                  if (ok) comment({ ...review, [task.id]: '' })
                                })
                              }
                            >
                              {review[task.id]?.trim() ? tr('退回并保留意见') : tr('通过审阅')}
                            </button>
                          </div>
                        )}
                      </article>
                    )
                  })
                ) : (
                  <p className="hint">{tr('还没有项目任务。')}</p>
                )
              ) : (
                contacts.map(record)
              )}
            </section>
          </div>
        )}
      </div>
    </Dialog>
  )
}

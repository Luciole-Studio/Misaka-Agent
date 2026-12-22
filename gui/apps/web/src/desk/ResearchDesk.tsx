import { tr } from '../locale'
import { useEffect, useRef, useState } from 'react'
import { BookOpen, FilePlus2, FileText, NotebookPen, RefreshCw } from 'lucide-react'
import { useCopies } from './Copies'
import { Lesson, useLesson } from './Lesson'
import { grants, type Grant, type DeskRun } from './service'
import type { ReadingHandoff } from './NativeReading'
import { paths, refresh, id as makeId, type Material, type Notify, type Setup, type TextAnchor } from '../api'
import { PlanCard } from './PlanCard'
import { Reading } from './Reading'
import { RunPage } from './RunPage'
import { allowed, deskPath, pageList, statuses, useDeskActions, type DeskState } from './service'

export type DeskLaunch = {
  fromGoal?: boolean
  version?: number
  readAction?: string
  planSeed?: import('./PlanCard').PlanSeed
  sourceIds?: string[]
  tutorial?: boolean
  page?: number
  note?: string
  question?: string
  sourceId?: string
  runId?: string
  readingLimit?: number
  readingModel?: string
  readingId?: string
  readingNodeId?: string
  readingFocus?: string
  readingLenses?: string[]
  readingUsing?: string[]
}
type Props = {
  w: string
  openStudy?: (id: string) => void
  openGoal?: (id: string) => void
  launch: DeskLaunch
  capabilities?: string[]
  settingsPath?: string
  setup: Setup
  docs: Material[]
  desk: DeskState
  notice: Notify
  read: (source: string, page: number, anchor?: TextAnchor) => void
  upload: () => void
  settings: () => void
}

type Tab = 'read' | 'plan' | 'run'
type Position = {
  planId?: string
  editId?: string
  additional?: Grant[]
  real?: boolean
  tab: Tab
  sourceId: string
  page: number
  runId: string
}
function restore(w: string) {
  try {
    const value = JSON.parse(sessionStorage.getItem('desk:' + w) || 'null') as Position | null
    if (value && ['read', 'plan', 'run'].includes(value.tab)) return value
  } catch {}
}

export function ResearchDesk({
  w,
  openStudy,
  openGoal,
  launch,
  setup,
  docs,
  desk,
  notice,
  read,
  upload,
  settings,
  capabilities = [],
  settingsPath,
}: Props) {
  const actions = useDeskActions(w, desk.revision, notice)
  const copies = useCopies()
  const guide = useLesson()
  const multi = capabilities.includes('deskMaterials')
  const supportsReadingSelections = capabilities.includes('readingSelections')
  const [readingHandoff, setReadingHandoff] = useState<ReadingHandoff>()
  const [last] = useState(() =>
    !launch.readAction && launch.question === undefined && !launch.runId && !launch.sourceId
      ? copies.get<Position | undefined>('position', restore(w))
      : undefined,
  )
  const [tab, setTab] = useState<Tab>(() =>
    launch.runId
      ? 'run'
      : launch.question !== undefined && !launch.readAction
        ? 'plan'
        : launch.sourceId
          ? 'read'
          : (last?.tab ?? (desk.runs.length ? 'run' : 'read')),
  )
  const [runId, setRunId] = useState(launch.runId ?? last?.runId)
  const run = desk.runs.find((r) => r.id === runId) ?? desk.runs[0]
  const [source, select] = useState(
    launch.sourceId ?? last?.sourceId ?? run?.sourceId ?? desk.notes[0]?.sourceId,
  )
  const doc = docs.find((d) => d.id === source) ?? docs[0]
  const [position, go] = useState(launch.page ?? last?.page ?? 1)
  const [planId, newPlan] = useState(last?.planId ?? makeId())
  const [editId, revise] = useState(last?.editId)
  const editing = desk.runs.find((r) => r.id === editId && r.status === 'planned')
  const [additional, setAdditional] = useState<Grant[]>(
    () =>
      last?.additional ??
      (launch.sourceIds ?? []).slice(1).map((sourceId) => ({
        sourceId,
        ranges: [{ first: 1, last: docs.find((d) => d.id === sourceId)?.pages ?? 1 }],
      })),
  )
  const [legacyChoice, confirmOne] = useState(!multi && additional.length > 0)
  const page = doc && position >= 1 && position <= doc.pages ? position : 1
  const [startNote, setStartNote] = useState<string>()
  const [focusNote, focus] = useState<string | undefined>(launch.note)
  const [runVersion, pickVersion] = useState<number | undefined>(launch.version)
  const [real, setReal] = useState(last?.real ?? false)
  const [policy, changePolicy] = useState<string>()
  const [initial, setInitial] = useState(launch.question ?? '')
  const scroll = useRef<HTMLDivElement>(null)
  const sample = !!doc && desk.sampleId === doc.id
  const localOnly = !!doc && desk.localOnly?.includes(doc.id)
  const layerParents = (desk as DeskState & { layerParents?: Record<string, string> }).layerParents ?? {}
  const affectedIds = new Set([doc?.id])
  for (const [child, parent] of Object.entries(layerParents)) {
    if (affectedIds.has(parent)) affectedIds.add(child)
  }
  const affected = desk.runs.filter(
    (r) => grants(r).some((g) => affectedIds.has(g.sourceId)) && !r.practice && r.status !== 'revoked',
  )
  const delivered = affected.filter((r) => r.status === 'done' || r.status === 'limited').length
  const notes = desk.notes.filter((n) => n.sourceId === doc?.id)
  const eligible = desk.notes
    .filter((n) => n.sourceId === doc?.id || additional.some((g) => g.sourceId === n.sourceId))
    .flatMap((n) => {
      if (!n.runId) return [n]
      const origin = desk.runs.find((r) => r.id === n.runId && r.status !== 'revoked')
      return origin
        ? [
            {
              ...n,
              required: grants(origin),
              ranges: grants(origin).find((g) => g.sourceId === n.sourceId)?.ranges ?? allowed(origin),
            },
          ]
        : []
    })
  const active = tab === 'run' && !run ? 'read' : tab
  useEffect(() => {
    if (scroll.current) scroll.current.scrollTop = 0
    try {
      // Only navigation is remembered here. Private text stays in the local service.
      const next = { tab: active, sourceId: doc?.id, page, runId: run?.id, planId, editId, additional, real }
      copies.put('position', next)
      if (active === 'plan' && doc) copies.put('plan:' + planId + ':position', next)
      sessionStorage.setItem('desk:' + w, JSON.stringify(next))
    } catch {}
  }, [w, active, doc?.id, page, run?.id, planId, editId, additional, real])
  function resetExcerpts() {
    const key = 'plan:' + planId + ':fields'
    const saved = copies.get<Record<string, unknown> | null>(key, null)
    if (saved) copies.put(key, { ...saved, chosen: [] })
  }
  function changePrimary(value: string) {
    if (active === 'plan') {
      const swap = additional.find((g) => g.sourceId === value)
      if (swap && doc) {
        copies.put('plan:' + planId + ':' + value, swap.ranges)
        setAdditional(
          additional.map((g) =>
            g === swap
              ? {
                  sourceId: doc.id,
                  ranges: copies.get('plan:' + planId + ':' + doc.id, [{ first: 1, last: doc.pages }]),
                }
              : g,
          ),
        )
      }
      resetExcerpts()
    } else {
      setAdditional(additional.filter((g) => g.sourceId !== value))
      resetExcerpts()
    }
    choose(value)
  }
  function choose(sourceId: string, p = 1) {
    changePolicy(undefined)
    select(sourceId)
    setReal(false)
    setStartNote(undefined)
    focus(undefined)
    go(p)
  }
  function fromReading(question: string, materials: Grant[], handoff?: ReadingHandoff) {
    if (!materials.length || materials.some((m) => desk.localOnly?.includes(m.sourceId)) || !setup.configured)
      return
    const [first, ...rest] = materials
    const draft = makeId()
    copies.put('plan:' + draft + ':' + first.sourceId, first.ranges)
    choose(first.sourceId, first.ranges[0].first)
    setAdditional(rest.map(({ sourceId, ranges }) => ({ sourceId, ranges })))
    setReadingHandoff(supportsReadingSelections && handoff?.selections.length ? handoff : undefined)
    newPlan(draft)
    revise(undefined)
    setInitial(question)
    setReal(true)
    setTab('plan')
  }
  function startReading(question: string, peer?: { id: string; page: number }) {
    if (!doc || localOnly || !setup.configured) return
    const draft = makeId()
    copies.put('plan:' + draft + ':' + doc.id, [{ first: page, last: page }])
    setAdditional(peer ? [{ sourceId: peer.id, ranges: [{ first: peer.page, last: peer.page }] }] : [])
    setReadingHandoff(undefined)
    newPlan(draft)
    revise(undefined)
    setInitial(question)
    setStartNote(undefined)
    setReal(true)
    setTab('plan')
  }
  function start(noteId?: string) {
    if ((active === 'run' && !editId) || (editId && !editing)) {
      revise(undefined)
      newPlan(makeId())
      setAdditional([])
      setReadingHandoff(undefined)
      setInitial('')
    }
    setStartNote(noteId)
    setTab('plan')
  }
  function restorePlan(position: Position) {
    if (!position.planId || !docs.some((d) => d.id === position.sourceId)) return
    if (position.editId && !desk.runs.some((r) => r.id === position.editId && r.status === 'planned')) {
      notice(tr('原计划已处理，不能再替换。可以从最新记录重新拟定。'), true)
      return
    }
    newPlan(position.planId)
    choose(position.sourceId, position.page)
    setReal(!!position.real)
    setAdditional(position.additional ?? [])
    setReadingHandoff(undefined)
    revise(position.editId)
    setInitial('')
    setTab('plan')
  }
  function openRun(id: string, version?: number) {
    const target = desk.runs.find((r) => r.id === id)
    if (target && target.sourceId !== doc?.id) choose(target.sourceId, target.first)
    setRunId(id)
    pickVersion(version)
    setInitial('')
    setTab('run')
  }
  const [derived, setDerived] = useState<{ key: string; run: DeskRun }>()
  function deepen() {
    if (!run) return
    const next = makeId()
    choose(run.sourceId, run.first)
    setAdditional(
      grants(run)
        .slice(1)
        .map(({ sourceId, ranges }) => ({ sourceId, ranges })),
    )
    setReadingHandoff(undefined)
    newPlan(next)
    revise(undefined)
    setStartNote(undefined)
    setInitial(run.question)
    setDerived({ key: next, run })
    setReal(true)
    setTab('plan')
  }
  function editPlan() {
    if (!run) return
    if (run.practice && guide.state.run === run.id) guide.set({ step: 3 })
    choose(run.sourceId, run.first)
    setAdditional(
      grants(run)
        .slice(1)
        .map(({ sourceId, ranges }) => ({ sourceId, ranges })),
    )
    setReadingHandoff(undefined)
    revise(run.id)
    newPlan(makeId())
    setReal(!run.practice)
    setInitial(run.question)
    setTab('plan')
  }
  async function example(lesson = false) {
    const id = desk.sampleId || (await actions.send({ action: 'sample' }))?.sampleId
    if (id) {
      choose(id, lesson ? 4 : 1)
      newPlan(makeId())
      setInitial('')
      setAdditional([])
      setReadingHandoff(undefined)
      revise(undefined)
      if (lesson) guide.set({ step: 0 })
      setTab('read')
    }
  }
  const opened = useRef(false)
  useEffect(() => {
    if (opened.current) return
    opened.current = true
    if (launch.tutorial) void example(true)
    if (
      !launch.fromGoal &&
      !run?.goalId &&
      launch.runId === run?.id &&
      run?.canResumeOnOpen &&
      run.status === 'interrupted'
    )
      void actions.send({ action: 'resumeOnOpen', runId: run.id })
  }, [])
  return (
    <section data-reading={setup.preferences?.readingSize} className="desk" aria-label={tr('共读与研究')}>
      <div className="desk-tabs" role="group" aria-label={tr('研究工作台')}>
        <button aria-pressed={active === 'read'} onClick={() => setTab('read')}>
          <BookOpen />
          {tr('原文与共读')}
        </button>
        <button aria-pressed={active === 'plan'} onClick={() => start()}>
          <NotebookPen />
          {tr('新建研究')}
        </button>
        {run && (
          <button aria-pressed={active === 'run'} onClick={() => setTab('run')}>
            <FileText />
            {tr('当前研究')}
          </button>
        )}
        <div className="grow" />
        <button
          aria-label={tr('刷新工作台')}
          title={tr('刷新工作台')}
          className="icon"
          disabled={actions.busy}
          onClick={() => refresh(deskPath(w), paths.sources(w), paths.setup)}
        >
          <RefreshCw />
        </button>
      </div>
      <div className="scroll desk-scroll" ref={scroll}>
        <div className={'desk-wrap' + (active === 'read' ? ' reading' : '')}>
          {Object.keys(copies.rows).some(
            (k) => k.startsWith('plan:') && k.endsWith(':position') && copies.rows[k].value,
          ) && (
            <details className="working-plans">
              <summary>{tr('本机计划草稿')}</summary>
              {Object.keys(copies.rows)
                .filter((k) => k.startsWith('plan:') && k.endsWith(':position'))
                .map((k) => {
                  const saved = copies.get<Position | undefined>(k, undefined)
                  if (!saved || !saved.planId) return null
                  return (
                    <button key={k} className="text-btn" onClick={() => restorePlan(saved)}>
                      {docs.find((d) => d.id === saved.sourceId)?.name} ·{' '}
                      {(
                        copies.get<{ question: string }>('plan:' + saved.planId + ':fields', { question: '' })
                          .question || tr('尚未填写问题')
                      ).slice(0, 48)}
                    </button>
                  )
                })}
            </details>
          )}
          {((active === 'run' && run?.practice) || (active !== 'run' && sample && !real)) && (
            <Lesson
              guide={guide}
              run={run}
              notes={notes}
              page={page}
              tab={active}
              restart={() => void example(true)}
              read={(n) => {
                go(n)
                setTab('read')
              }}
            />
          )}
          {active === 'run' && run ? (
            <>
              {desk.runs.length > 1 && (
                <select aria-label={tr('切换研究')} value={run.id} onChange={(e) => openRun(e.target.value)}>
                  {desk.runs.map((r, i) => (
                    <option key={r.id} value={r.id}>
                      {desk.runs.length - i} · {tr(statuses[r.status])} · {r.question} ·{' '}
                      {pageList(allowed(r))}
                    </option>
                  ))}
                </select>
              )}
              <RunPage
                openGoal={openGoal}
                openStudy={openStudy}
                openRun={openRun}
                deepen={capabilities.includes('deskDerive') ? deepen : undefined}
                sourcePack={capabilities.includes('sourcePack')}
                expandable={capabilities.includes('researchExtensions')}
                key={run.id}
                run={run}
                initialVersion={runVersion}
                name={docs.find((d) => d.id === run.sourceId)?.name ?? tr('材料暂不可用')}
                actions={actions}
                notice={notice}
                warnRemaining={setup.preferences?.warnRemaining}
                editPlan={capabilities.includes('deskPlanEdit') ? editPlan : undefined}
                onExport={() => guide.advance(7, run.id)}
                read={(p, anchor, sid) => {
                  read(sid ?? run.sourceId, p, anchor)
                  if (p === 5 && run.practice) guide.advance(5, run.id)
                }}
                reread={(note) => {
                  choose(note.sourceId, note.page)
                  focus(note.id)
                  setTab('read')
                  notice(tr('已带回共读，原私注保持不变。'))
                }}
              />
            </>
          ) : !doc ? (
            <div className="desk-welcome">
              <BookOpen />
              <h2>{tr('从一页原文开始')}</h2>
              <p>{tr('《安平县赈务摘录》里，“十有其九”说的是哪些人？')}</p>
              <p className="desk-caption">
                {tr('用六页虚构县志体验批注、核对与改稿。固定演示在本机运行，无需连接模型。')}
              </p>
              <div className="desk-line">
                <button className="primary" disabled={actions.busy} onClick={() => example()}>
                  {tr('打开六页示例')}
                </button>
                <button className="secondary" onClick={upload}>
                  <FilePlus2 />
                  {tr('导入材料')}
                </button>
              </div>
              <p className="desk-caption">{tr('支持有文字层的 PDF、Markdown 和纯文本')}</p>
            </div>
          ) : (
            <>
              <div className="desk-line desk-library">
                <select
                  aria-label={tr('当前材料')}
                  value={doc.id}
                  onChange={(e) => changePrimary(e.target.value)}
                >
                  {docs.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.name} · {d.pages} {tr('页')}
                      {docs.some((other) => other.name === d.name && other.id !== d.id) &&
                        ' · ' + tr('编号 {id}').replace('{id}', d.id.slice(-7))}
                    </option>
                  ))}
                </select>
                {!sample && (
                  <button className="secondary" disabled={actions.busy} onClick={() => example()}>
                    {tr('打开六页示例')}
                  </button>
                )}
                <button className="secondary" onClick={upload}>
                  <FilePlus2 />
                  {tr('导入材料')}
                </button>
                <button className="text-btn" disabled={actions.busy} onClick={() => changePolicy(doc.id)}>
                  {localOnly ? tr('仅本机阅读 · 更改') : tr('设为仅本机阅读')}
                </button>
              </div>
              {policy === doc.id && (
                <div className="desk-caution">
                  {localOnly ? (
                    <p>{tr('解除后可重新选择这份材料交给模型。已撤回的研究和已清除的内容无法恢复。')}</p>
                  ) : (
                    <>
                      <p>{tr('此材料将不能再加入模型对话和研究。原有对话和已发出的内容无法收回。')}</p>
                      {affectedIds.size > 1 && (
                        <p>
                          {tr('从本版派生的 {count} 份校订材料也将限制为本机阅读。').replace(
                            '{count}',
                            String(affectedIds.size - 1),
                          )}
                        </p>
                      )}
                      {affected.length > 0 && (
                        <>
                          <p>
                            {tr(
                              '将撤回使用此材料的全部 {count} 项模型研究，其中已交付 {delivered} 项。正在进行的研究会停止。',
                            )
                              .replace('{count}', String(affected.length))
                              .replace('{delivered}', String(delivered))}
                          </p>
                          <p>
                            {tr(
                              '交接记录、追问与答复、研究依据和未采用的模型稿将被清除，解除限制后也无法恢复。',
                            )}
                          </p>
                          <p>{tr('手改稿、已采用稿和作者草稿仅保留本机副本。演示研究不受影响。')}</p>
                        </>
                      )}
                    </>
                  )}
                  <div className="desk-line">
                    <button className="secondary" onClick={() => changePolicy(undefined)}>
                      {tr('取消')}
                    </button>
                    <button
                      className="primary"
                      disabled={actions.busy}
                      onClick={async () => {
                        if (
                          await actions.send({ action: 'privacy', sourceId: doc.id, localOnly: !localOnly })
                        ) {
                          setReal(false)
                          changePolicy(undefined)
                        }
                      }}
                    >
                      {localOnly ? tr('允许重新选择') : tr('确认仅本机阅读')}
                    </button>
                  </div>
                </div>
              )}
              {sample && (
                <div className="desk-line desk-mode">
                  <span>
                    {real
                      ? tr('六页虚构材料 · 将使用真实模型')
                      : tr('六页虚构材料 · 固定演示 · 0 次模型调用')}
                  </span>
                  {active === 'plan' && setup.configured && !localOnly && (
                    <button
                      className="text-btn"
                      onClick={() => {
                        const prior = copies.get<{ question: string }>('plan:' + planId + ':fields', {
                          question: initial,
                        })
                        setInitial(prior.question)
                        newPlan(makeId())
                        revise(undefined)
                        setReal(!real)
                      }}
                    >
                      {real ? tr('改用固定演示') : tr('改用真实模型')}
                    </button>
                  )}
                </div>
              )}
              {sample && active === 'read' && !notes.length && (
                <div className="desk-onboard">
                  <div>
                    <h3>{tr('“十有其九”指哪些人？')}</h3>
                    <p className="desk-caption">
                      {tr('对照第 4 页与附注，在“我的问题”写下疑问。保存私注后，可以只把问题交给研究组。')}
                    </p>
                  </div>
                  <button className="secondary" onClick={() => go(page === 5 ? 4 : 5)}>
                    {page === 5 ? tr('对照第 4 页') : tr('试读第 5 页附注')}
                  </button>
                </div>
              )}
              <div hidden={active !== 'read'}>
                <Reading
                  supportsLayers={capabilities.includes('readingLayers')}
                  nativeReading={
                    capabilities.includes('nativeReading')
                      ? {
                          model:
                            launch.readingModel ||
                            (setup.configured && !setup.preferences?.localOnly
                              ? setup.coordinatorModel || ''
                              : ''),
                          question: launch.readAction ? launch.question : undefined,
                          action: launch.readAction,
                          sourceIds: launch.readAction ? launch.sourceIds : undefined,
                          limit: launch.readingLimit,
                          readingId: launch.readingId,
                          nodeId: launch.readingNodeId,
                          focus: launch.readingFocus,
                          lenses: launch.readingLenses,
                          using: launch.readingUsing,
                          supportsReadingSelections,
                          plan: fromReading,
                        }
                      : undefined
                  }
                  startReading={multi ? startReading : undefined}
                  configured={setup.configured}
                  blocked={desk.localOnly}
                  chooseSource={choose}
                  documents={capabilities.includes('drafts') ? docs : undefined}
                  key={doc.id}
                  doc={doc}
                  page={page}
                  go={go}
                  w={w}
                  notes={notes}
                  focusNote={focusNote}
                  runs={desk.runs}
                  actions={actions}
                  notice={notice}
                  plan={start}
                  openRun={openRun}
                  read={(p) => read(doc.id, p)}
                />
              </div>
              {active === 'plan' && legacyChoice ? (
                <div className="desk-caution">
                  {tr('旧服务只接受一份材料。原选择和问题已保留，请确认本次范围。')}
                  <button
                    className="secondary"
                    onClick={() => {
                      setAdditional([])
                      confirmOne(false)
                    }}
                  >
                    {tr('仅使用当前材料')}
                  </button>
                </div>
              ) : active === 'plan' && sample && !real && additional.length ? (
                <div className="desk-caution">
                  {tr('固定演示仅使用示例。请切换至真实模型或移出对照材料。')}
                  <button className="secondary" onClick={() => setAdditional([])}>
                    {tr('仅保留示例')}
                  </button>
                </div>
              ) : active === 'plan' && localOnly && (!sample || real) ? (
                <p className="desk-caution">{tr('仅本机阅读。可继续查原文、写私注，不能发送到模型。')}</p>
              ) : (
                active === 'plan' && (
                  <PlanCard
                    supportsNative={capabilities.includes('deskNativeResearch')}
                    supportsReadingSelections={supportsReadingSelections}
                    readingHandoff={readingHandoff}
                    languageControl={capabilities.includes('deskDerive')}
                    derive={derived?.key === planId ? derived.run : undefined}
                    seed={launch.planSeed}
                    key={planId + ':' + doc.id + ':' + real}
                    workspace={w}
                    draftKey={planId}
                    editing={editing}
                    allowControl={capabilities.includes('deskSupplement')}
                    multi={multi}
                    settingsPath={settingsPath}
                    supportsMarket={capabilities.includes('market')}
                    documents={docs}
                    additional={additional}
                    blocked={desk.localOnly ?? []}
                    changeAdditional={setAdditional}
                    doc={doc}
                    practice={sample && !real}
                    setup={setup}
                    initial={initial}
                    notes={
                      startNote
                        ? [...eligible].sort(
                            (a, b) => Number(b.id === startNote) - Number(a.id === startNote),
                          )
                        : eligible
                    }
                    actions={actions}
                    notice={notice}
                    openRun={(id) => {
                      copies.put('plan:' + planId + ':position', undefined)
                      copies.put('plan:' + planId + ':fields', undefined)
                      newPlan(makeId())
                      revise(undefined)
                      setAdditional([])
                      setReadingHandoff(undefined)
                      openRun(id)
                    }}
                    settings={settings}
                    read={(p, sid) => read(sid ?? doc.id, p)}
                  />
                )
              )}
            </>
          )}
        </div>
      </div>
    </section>
  )
}

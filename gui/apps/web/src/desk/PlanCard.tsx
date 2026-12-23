import { tr } from '../locale'
import { GenerationFields, generationIssue, profileText } from '../GenerationControls'
import type { Generation } from '../api'
import { useCopy, useCopies } from './Copies'
import { acceptable, Materials, size } from './Materials'
import { MethodPicker, type MethodChoice } from '../Marketplace'
import { grants, type Grant, type DeskRun } from './service'
import { useState, useEffect } from 'react'
import { ArrowRight, BookOpenCheck, LockKeyhole, Plus, Users } from 'lucide-react'
import {
  api,
  modelLabel,
  paths,
  refresh,
  stepIssue,
  stepProvider,
  type Material,
  type Notify,
  type Setup,
} from '../api'
import {
  covers,
  coversMaterials,
  deskError,
  excerpt,
  maxReadingSelectionChars,
  maxReadingSelections,
  pageList,
  type DeskActions,
  type PrivateNote,
  type Plan,
  type Selection,
  type PageRange,
  type RunReadingSelection,
} from './service'
import type { ReadingHandoff } from './NativeReading'

const exampleQuestion = '凭这份材料能否说全县九成灾户领到了粮？'
const exampleReaders = ['初读员', '复核员']
const exampleTopic = '本县赈灾与救助'
const demoModel = '演示'
const coordinatorRole = '总管'

export type PlanSeed = {
  mode?: 'standard' | 'deep'
  members?: string[]
  method?: MethodChoice
  limit?: number
  outputLanguage?: 'zh-CN' | 'en' | 'ja'
}
type Props = {
  derive?: DeskRun
  languageControl?: boolean
  seed?: PlanSeed
  workspace?: string
  draftKey?: string
  documents?: Material[]
  additional?: Grant[]
  blocked?: string[]
  supportsMarket?: boolean
  supportsNative?: boolean
  supportsReadingSelections?: boolean
  readingHandoff?: ReadingHandoff
  allowControl?: boolean
  multi?: boolean
  editing?: DeskRun
  changeAdditional?: (v: Grant[]) => void
  settingsPath?: string
  doc: Material
  practice: boolean
  initial: string
  notes: PrivateNote[]
  setup: Setup
  actions: DeskActions
  notice: Notify
  settings: () => void
  openRun: (id: string) => void
  read: (page: number, source?: string) => void
}

export function PlanCard({
  derive,
  languageControl,
  seed,
  workspace = '',
  draftKey = 'new',
  documents = [],
  additional = [],
  blocked = [],
  allowControl = false,
  multi = false,
  supportsMarket = false,
  supportsNative = false,
  supportsReadingSelections = false,
  readingHandoff,
  editing,
  changeAdditional,
  settingsPath,
  doc,
  practice,
  initial,
  notes,
  setup,
  actions,
  notice,
  settings,
  openRun,
  read,
}: Props) {
  const key = 'plan:' + draftKey + ':'
  const prefs = setup.preferences
  const copies = useCopies()
  const [adding, setAdding] = useState(false)
  const defaults =
    editing?.mode ?? (practice ? 'standard' : derive ? 'deep' : (seed?.mode ?? prefs?.mode ?? 'standard'))
  const [fields, change] = useCopy(key + 'fields', {
    outputLanguage:
      editing?.outputLanguage ??
      derive?.outputLanguage ??
      seed?.outputLanguage ??
      ('zh-CN' as NonNullable<Plan['outputLanguage']>),
    question: initial || (practice ? exampleQuestion : ''),
    method: (editing?.method ?? (!practice ? seed?.method : null) ?? null) as MethodChoice | null,
    limit: String(editing?.limit ?? seed?.limit ?? prefs?.limit ?? ''),
    mode: defaults as Plan['mode'],
    members:
      editing?.members ??
      (!practice ? seed?.members : undefined) ??
      (defaults === 'deep' ? setup.sisters.slice(0, 2) : []),
    allowSupplement: editing?.allowSupplement ?? true,
    engine: (editing?.driver === 'native' || editing?.engine === 'native' ? 'native' : '') as '' | 'native',
    planApproval: editing?.planApproval ?? false,
    generationSettings: editing?.generationSettings ?? ({} as Generation),
    rolesGeneration: editing?.rolesGeneration ?? ({} as Record<string, Generation>),
    whole: practice,
    preference: editing?.independent,
    both: editing?.twoReaders ?? false,
    heterogeneous: editing?.differentModels ?? false,
    topic: editing?.topic ?? (practice ? exampleTopic : ''),
    chosen:
      editing?.chosen.map(({ noteId, noteVersion, part, value }) => ({ noteId, noteVersion, part, value })) ??
      ([] as Selection[]),
    readingSelections: (readingHandoff?.selections ??
      editing?.readingSelections ??
      []) as RunReadingSelection[],
    readingRequired: (readingHandoff?.materials ??
      (editing?.readingSelections?.length ? grants(editing) : [])) as Grant[],
  })
  const { question, method, limit, mode, members, whole, preference, both, heterogeneous, topic, chosen } =
    fields
  const { engine = '', planApproval = false, readingSelections = [], readingRequired = [] } = fields
  const [downgradeError, setDowngradeError] = useState('')
  function update<K extends keyof typeof fields>(key: K) {
    type Value = (typeof fields)[K]
    return (value: Value | ((old: Value) => Value)) =>
      change((old) => ({ ...old, [key]: typeof value === 'function' ? value(old[key]) : value }))
  }
  const setQuestion = update('question'),
    setMethod = update('method'),
    setLimit = update('limit'),
    setMode = update('mode'),
    setMembers = update('members'),
    setWhole = update('whole'),
    setPreference = update('preference'),
    setBoth = update('both'),
    setHeterogeneous = update('heterogeneous'),
    setTopic = update('topic'),
    setChosen = update('chosen'),
    setReadingSelections = update('readingSelections'),
    setReadingRequired = update('readingRequired')
  const [ranges, setRanges] = useCopy<PageRange[]>(
    key + doc.id,
    derive && derive.sourceId === doc.id
      ? grants(derive)[0].ranges
      : editing && editing.sourceId === doc.id
        ? grants(editing)[0].ranges
        : [{ first: 1, last: doc.pages }],
  )
  const first = ranges[0].first,
    last = ranges.at(-1)!.last
  useEffect(() => {
    if (!copies.rows[key + 'fields']) copies.put(key + 'fields', fields)
  }, [key])
  const readers = practice ? exampleReaders : setup.sisters
  const model = practice ? demoModel : setup.coordinatorModel
  const other = practice ? [] : additional
  const materials = [{ sourceId: doc.id, ranges }, ...other]
  const count = materials.reduce((n, g) => n + size(g.ranges), 0)
  const granted = (n: PrivateNote, primary = ranges) => {
    const grant = n.sourceId === doc.id ? primary : other.find((g) => g.sourceId === n.sourceId)?.ranges
    return (
      !!grant &&
      covers(grant, n) &&
      !n.required?.some((need) => {
        const chosenRanges =
          need.sourceId === doc.id ? primary : other.find((g) => g.sourceId === need.sourceId)?.ranges
        return (
          !chosenRanges || !covers(chosenRanges, { ...n, page: need.ranges[0].first, ranges: need.ranges })
        )
      })
    )
  }
  const validPages =
    count <= 500 &&
    other.every((g) =>
      acceptable(
        g,
        documents.find((d) => d.id === g.sourceId),
      ),
    ) &&
    ranges.every(
      ({ first, last }, i) =>
        Number.isInteger(first) &&
        Number.isInteger(last) &&
        first > (ranges[i - 1]?.last ?? 0) &&
        last >= first &&
        last <= doc.pages,
    )
  const full =
    validPages &&
    size(ranges) === doc.pages &&
    other.every((g) => size(g.ranges) === documents.find((d) => d.id === g.sourceId)?.pages)
  const truncated = validPages && materials.some((g) => size(g.ranges) > 4)
  const deep = mode === 'deep'
  const independent =
    members.length > 0 &&
    (preference ?? (prefs?.recommendIndependent !== false && deep && whole && full && truncated))
  const pairAvailable = independent && members.length >= (deep ? 3 : 2)
  const twoReaders = pairAvailable && both
  const differentModels = twoReaders && !practice && heterogeneous
  const stageOf = (m: string) => {
    const index = members.indexOf(m)
    if (index < 0) return ''
    if (index < (twoReaders ? 2 : Number(independent))) return 'cold'
    return deep && index === members.length - 1 ? 'review' : ''
  }
  const memberModel = (m: string) =>
    practice ? demoModel : prefs?.stageModels?.[stageOf(m)] || setup.sisterModels?.[m]
  const custom = !practice && setup.modelCapabilities
  const roleKey = (s: string) => (s === coordinatorRole ? 'last_order' : s)
  const roleSettings = Object.fromEntries(
    [coordinatorRole, ...members].flatMap((name) => {
      const key = roleKey(name)
      const options = fields.rolesGeneration?.[key]
      return options && Object.keys(options).length ? [[key, options]] : []
    }),
  )
  const recipients = [coordinatorRole, ...members].map((name, index) => {
    const ref = index === 0 ? model : (memberModel(name) ?? '')
    const id = ref.split('/', 1)[0]
    const provider = setup.providers.find((p) => p.id === id)
    const issue = id === stepProvider ? stepIssue(provider, ref.slice(id.length + 1)) : ''
    const key = roleKey(name)
    const caps = setup.modelCapabilities?.[ref]
    const source = {
      ...prefs?.generationSettings,
      ...prefs?.rolesGeneration?.[key],
      ...prefs?.stageGeneration?.[stageOf(name)],
      ...fields.generationSettings,
    }
    const settings = { ...source, ...roleSettings[key] }
    const conflict =
      !practice && prefs?.allowedLocalModel && ref !== prefs.allowedLocalModel
        ? tr('本项目只允许指定的本机模型，请调整接收者。')
        : custom && ref
          ? generationIssue(caps, settings)
          : ''
    return {
      name,
      label: index === 0 ? tr('总管') : name,
      ref,
      address: caps?.endpoint || provider?.baseUrl,
      issue: issue || conflict,
      source,
      settings,
    }
  })
  const setupIssue = recipients.find((r) => r.issue)?.issue
  const sameModel = twoReaders && memberModel(members[0]) === memberModel(members[1])
  const available = notes.filter((n) => validPages && granted(n))
  const selectedNote = (s: Selection) =>
    available.find((n) => s.noteId === n.id && n.version === s.noteVersion)
  const exact = (s: Selection) =>
    !!s.value.trim() && s.value.length <= 4000 && !!selectedNote(s)?.[s.part].includes(s.value)
  const validReadingSelection = (s: RunReadingSelection) =>
    !!s.readingId &&
    Number.isInteger(s.revision) &&
    s.revision >= 0 &&
    !!s.nodeId &&
    Number.isInteger(s.sectionIndex) &&
    s.sectionIndex >= 0 &&
    !!s.value.trim() &&
    s.value.length <= maxReadingSelectionChars
  const readingGrantsCovered =
    !readingSelections.length || !readingRequired.length || coversMaterials(materials, readingRequired)
  const readingValid =
    !readingSelections.length ||
    (supportsReadingSelections &&
      readingSelections.length <= maxReadingSelections &&
      readingSelections.every(validReadingSelection) &&
      readingGrantsCovered)
  const ready = practice || (setup.configured && !!model && !setupIssue)
  const missing = members.some((m) => !readers.includes(m) || !memberModel(m))
  const coldCount = twoReaders ? 2 : Number(independent)
  const minimum = members.length + (deep ? 3 : 1) + coldCount
  const validLimit = practice || (Number.isInteger(+limit) && +limit >= minimum && +limit <= 5000)
  const useNative = supportsNative && !practice && engine === 'native'
  const hasGenerationOverride = (g?: Generation) =>
    !!g && (g.maxOutput != null || g.contextWindow != null || !!(g.reasoning && g.reasoning !== 'auto'))
  const nativeCustomGeneration =
    hasGenerationOverride(fields.generationSettings) ||
    Object.values(roleSettings).some(hasGenerationOverride)
  const nativeMinMembers = deep ? 2 : 1
  const nativeMissingMembers =
    readers.length >= nativeMinMembers &&
    (members.length !== readers.length || !readers.every((m) => members.includes(m)))
  const nativeModelMismatch = members.some(
    (m) => !setup.sisterModels?.[m] || memberModel(m) !== setup.sisterModels[m],
  )
  function incomplete() {
    if (!practice && engine === 'native' && !supportsNative)
      return tr('当前服务暂不支持原生调度，请升级服务后再生成计划。')
    if (!practice && (prefs?.localOnly || materials.some((g) => blocked.includes(g.sourceId))))
      return tr('项目或材料仅限本机阅读。请核对隐私设置或移出受限材料。')
    if (!practice && prefs?.limit && +limit > prefs.limit)
      return tr('当前上限为 {limit} 次。请调低本次额度。').replace('{limit}', String(prefs.limit))
    if (other.length && !multi) return tr('当前服务仅支持一份材料，请确认后再继续。')
    if (!question.trim()) return tr('请填写研究问题。')
    if (!practice && question.trim().length < 2) return tr('请补充研究问题。')
    if (question.length > 4000) return tr('请将研究问题缩短到 4000 字以内。')
    if (!validPages) return tr('请核对授权页段。')
    if (!chosen.every(exact)) return tr('请核对勾选的共读片段。')
    if (readingSelections.length && (practice || useNative))
      return tr('领读段落仅可交给研究台默认调度。请切换调度方式或移除所选段落。')
    if (readingSelections.length > 0 && !supportsReadingSelections)
      return tr('当前服务暂不支持领读交接，请移除所选领读段落后再生成计划。')
    if (readingSelections.length > maxReadingSelections) return tr('每次最多交接 12 段领读结果。')
    if (readingSelections.some((s) => !validReadingSelection(s)))
      return tr('请核对所选领读段落的来源版本与字数。')
    if (!readingGrantsCovered)
      return tr('当前授权范围未覆盖所选领读段落对应的全部原始材料页段，请手动扩大授权或移除领读交接。')
    if (!ready) return tr('请先连接模型。')
    if (missing) return tr('请重新选择协作者。')
    if (deep && members.length < 2) return tr('深度研究至少需要两名协作者。')
    if (independent && !topic.trim()) return tr('请为独立初读填写中性主题。')
    if (differentModels && sameModel) return tr('请为两位初读者选择不同模型。')
    if (useNative) {
      if (derive || editing?.derivedFrom) return tr('从旧稿派生的研究请使用研究台默认调度。')
      if (readers.length > 3) return tr('原生调度最多支持 3 名协作者，请调整团队或使用研究台默认调度。')
      if (method) return tr('原生调度需使用默认研究方法，请先取消所选方法。')
      if (nativeCustomGeneration) return tr('原生调度需使用默认模型参数，请先清除本次窗口或推理覆盖。')
      if (independent) return tr('原生调度暂不支持独立初读，请先取消勾选独立初读。')
      if (!fields.allowSupplement) return tr('原生调度需要开启定向补证（允许追加补证）。')
      if (readers.length < nativeMinMembers)
        return deep
          ? tr('原生调度深度研究至少需要 2 名已配置协作者，请先添加协作者或切换为精简模式。')
          : tr('原生调度至少需要 1 名已配置协作者，请先添加协作者。')
      if (members.length < nativeMinMembers)
        return deep
          ? tr('原生调度深度研究至少需要选择 2 名协作者。')
          : tr('原生调度至少需要选择 1 名协作者。')
      if (nativeMissingMembers) return tr('原生调度需要勾选全部已配置协作者。')
      if (nativeModelMismatch) return tr('原生调度要求所选协作者的模型与当前配置一致。')
    }
    if (!validLimit) return tr('请填写 {minimum}–5000 次的调用上限。').replace('{minimum}', String(minimum))
  }
  const problem = incomplete()
  function changeRanges(next: PageRange[]) {
    setRanges(next)
    // A change of authority cancels the grant even if the page is later added back.
    setChosen((old) => old.filter((s) => notes.some((n) => n.id === s.noteId && granted(n, next))))
  }
  function changeRange(i: number, fields: Partial<PageRange>) {
    changeRanges(ranges.map((r, j) => (j === i ? { ...r, ...fields } : r)))
  }
  function pickMode(next: Plan['mode']) {
    if (next === mode) return
    setMode(next)
    setMembers(next === 'deep' ? readers.slice(0, 2) : [])
  }
  async function createReader() {
    setAdding(true)
    try {
      await api.post('/setup/sister', {
        specialty: readers.length ? '证据评估与独立复核' : '材料核对与出处整理',
      })
      await refresh(paths.setup, ...(settingsPath ? [settingsPath] : []))
      notice(tr('已添加协作者，请勾选本次参与的成员。'))
    } catch (e) {
      notice(deskError(e), true)
    } finally {
      setAdding(false)
    }
  }
  async function plan() {
    if (problem) return
    setDowngradeError('')
    const result = await actions.send({
      action: 'plan',
      planVersion: 1,
      ...(languageControl && !practice ? { outputLanguage: fields.outputLanguage ?? 'zh-CN' } : {}),
      ...(derive || editing?.derivedFrom ? { derivedFrom: derive?.id ?? editing?.derivedFrom } : {}),
      ...(custom
        ? { generationSettings: fields.generationSettings || {}, rolesGeneration: roleSettings }
        : {}),
      ...(useNative
        ? { engine: 'native' as const, planApproval, allowSupplement: fields.allowSupplement }
        : allowControl && !practice
          ? { allowSupplement: fields.allowSupplement }
          : {}),
      ...(other.length ? { materials } : {}),
      ...(supportsMarket && method && !practice ? { method } : {}),
      ...(editing ? { replacesRunId: editing.id } : {}),
      sourceId: doc.id,
      first,
      last,
      ranges,
      mode,
      question,
      practice,
      model,
      members,
      memberModels: Object.fromEntries(members.map((m) => [m, memberModel(m)!])),
      limit: practice ? 0 : +limit,
      independent,
      twoReaders,
      differentModels,
      topic: independent ? topic : '',
      chosen,
      ...(supportsReadingSelections && readingSelections.length > 0
        ? {
            readingSelections: readingSelections.map(
              ({ readingId, revision, nodeId, sectionIndex, value }) => ({
                readingId,
                revision,
                nodeId,
                sectionIndex,
                value,
              }),
            ),
          }
        : {}),
    })
    const created = result?.runs[0]
    if (!created) return
    if (useNative && (created.driver !== 'native' || created.planApproval !== planApproval)) {
      const msg = tr('服务未确认原生调度或审批策略，已阻止自动降级，请核对后端返回后再批准。')
      setDowngradeError(msg)
      notice(msg, true)
      return
    }
    openRun(created.id)
  }
  return (
    <fieldset className="desk-plan" disabled={actions.busy || adding}>
      <div className="desk-line desk-intro">
        <h2>
          {editing
            ? tr('修改第 {version} 版计划').replace('{version}', String(editing.planVersion ?? 1))
            : tr('拟定研究计划')}
        </h2>
        <span className="desk-caption">{tr('先选材料和分工，再核对计划并批准。')}</span>
      </div>
      <label className="desk-field">
        {tr('研究问题')}
        <textarea
          rows={Math.min(6, Math.max(2, question.split('\n').length))}
          maxLength={4000}
          aria-label={tr('研究问题')}
          placeholder={tr('你想用这份材料核对什么？')}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
      </label>
      {derive && (
        <p className="desk-caption">
          {tr('从研究 {id} 派生。请重新核对材料和预算，旧稿、私注和批准均不自动转交。').replace(
            '{id}',
            derive.id,
          )}
        </p>
      )}
      {languageControl && !practice && (
        <label className="desk-line">
          {tr('研究输出语言')}
          <select
            aria-label={tr('研究输出语言')}
            value={fields.outputLanguage ?? 'zh-CN'}
            onChange={(e) => update('outputLanguage')(e.target.value as NonNullable<Plan['outputLanguage']>)}
          >
            <option value="zh-CN">{tr('简体中文')}</option>
            <option value="ja">{tr('日本語')}</option>
            <option value="en">{tr('English')}</option>
          </select>
        </label>
      )}
      {question.length > 4000 && <p className="desk-caution">{tr('请将研究问题缩短到 4000 字以内。')}</p>}
      {practice && (
        <p className="desk-caption">{tr('离线演示按县志样题返回固定结果。更改题目不会调用模型。')}</p>
      )}
      <section className="desk-rule">
        <div className="desk-line">
          <h3>
            {other.length
              ? tr('材料 {number} · {name}').replace('{number}', '1').replace('{name}', doc.name)
              : tr('允许查阅范围')}
          </h3>
          <div className="grow" />
          <button
            className="text-btn"
            disabled={doc.pages > 500}
            onClick={() => changeRanges([{ first: 1, last: doc.pages }])}
          >
            {tr('全本 · {count} 页').replace('{count}', String(doc.pages))}
          </button>
        </div>
        <p className="desk-caption">
          {tr('按文件页序填写。先缩小结束页，再添加不连续页段。间隔页不交给研究组。')}
        </p>
        {ranges.map((r, i) => (
          <div className="desk-line desk-range" key={i}>
            {ranges.length > 1 && (
              <span className="desk-caption">{tr('授权范围 {index}').replace('{index}', String(i + 1))}</span>
            )}
            <label>
              {tr('起始页')}
              <input
                type="number"
                min={1}
                max={doc.pages}
                aria-label={i ? tr('第 {index} 段起始页').replace('{index}', String(i + 1)) : tr('起始页')}
                value={r.first || ''}
                onChange={(e) => changeRange(i, { first: Number(e.target.value) })}
              />
            </label>
            <label>
              {tr('结束页')}
              <input
                type="number"
                min={1}
                max={doc.pages}
                aria-label={i ? tr('第 {index} 段结束页').replace('{index}', String(i + 1)) : tr('结束页')}
                value={r.last || ''}
                onChange={(e) => changeRange(i, { last: Number(e.target.value) })}
              />
            </label>
            {ranges.length > 1 && (
              <button
                className="text-btn"
                aria-label={tr('移除第 {index} 段').replace('{index}', String(i + 1))}
                onClick={() => changeRanges(ranges.filter((_, j) => j !== i))}
              >
                {tr('移除')}
              </button>
            )}
          </div>
        ))}
        <div className="desk-line">
          <button
            className="text-btn"
            disabled={!validPages || last >= doc.pages || count >= 500 || ranges.length >= 32}
            onClick={() =>
              changeRanges([...ranges, { first: last + 1, last: Math.min(doc.pages, last + 500 - count) }])
            }
          >
            <Plus />
            {tr('添加页段')}
          </button>
          <div className={validPages ? 'desk-caption' : 'desk-caution'} aria-live="polite">
            {validPages ? (
              <>
                {tr('共 {count} 页').replace('{count}', String(count))} ·{' '}
                {other.length ? tr('授权范围合计') : tr('首次选入') + '　'}
                <strong>{!other.length && excerpt(ranges)}</strong>
              </>
            ) : count > 500 ? (
              tr('单次研究最多查阅 500 页。')
            ) : (
              tr('请按页序填写，页段不可重叠或超出材料。')
            )}
          </div>
        </div>
        {doc.needsOcr && <p className="desk-caution">{tr('有些页可能没有文字层。请先核对可读范围。')}</p>}
        {truncated && full && (
          <label className="desk-check">
            <input type="checkbox" checked={whole} onChange={(e) => setWhole(e.target.checked)} />
            {tr('需要对整份材料作出判断')}
          </label>
        )}
      </section>

      {multi && !practice && documents.length > 1 && changeAdditional && (
        <Materials
          docs={documents}
          primary={doc}
          other={other}
          blocked={blocked}
          read={read}
          change={(next) => {
            changeAdditional(next)
            setChosen((old) =>
              old.filter((s) =>
                notes.some(
                  (n) =>
                    n.id === s.noteId &&
                    (n.sourceId === doc.id ||
                      next.some((g) => g.sourceId === n.sourceId && covers(g.ranges, n))),
                ),
              ),
            )
          }}
        />
      )}
      <section className="desk-rule">
        <div className="desk-line">
          <h3>
            <LockKeyhole />
            {tr('相关共读')}
          </h3>
          <span className="desk-caption">
            {tr('仅你可见 · 已选 {count} 项').replace('{count}', String(chosen.length))}
          </span>
        </div>
        <p className="desk-caption">
          {tr('默认不附私注。总管和普通成员会收到你勾选的文字和出处。独立初读者看不到这些线索。')}
        </p>
        {notes
          .filter((n) => n.required && n.required.length > 1 && !granted(n))
          .map((n) => (
            <p className="desk-caption" key={n.id}>
              {tr('重读笔记「第 {version} 版」需要完整来源，当前不能勾选。').replace(
                '{version}',
                String(n.runVersion),
              )}{' '}
              {n.required?.map((g) => (g.name ?? tr('材料')) + ' ' + pageList(g.ranges)).join(tr('、'))}
            </p>
          ))}
        {chosen.some((s) => !selectedNote(s)) && (
          <p className="desk-caution">
            {tr('已选私注的版本或授权范围发生变化。')}
            <button className="secondary" onClick={() => setChosen(chosen.filter((s) => selectedNote(s)))}>
              {tr('移出失效的选择')}
            </button>
          </p>
        )}
        {available.length === 0 && (
          <p className="desk-caption">
            {notes.length
              ? tr('所选范围内没有私注。可直接在上方写中性问题，不附其他页的出处。')
              : tr('还没有相关私注，可以直接生成计划。')}
          </p>
        )}
        {available.map((n) => (
          <div key={n.id} className="desk-pick">
            <button className="text-btn" onClick={() => read(n.page, n.sourceId)}>
              <BookOpenCheck />
              {other.length > 0 &&
                tr('材料') + ' ' + (materials.findIndex((g) => g.sourceId === n.sourceId) + 1) + ' · '}
              {tr('第 {page} 页 · 私注第 {version} 版')
                .replace('{page}', String(n.page))
                .replace('{version}', String(n.version))}
              {n.sourceVersion && (
                <small title={n.sourceVersion}>
                  {tr('来源版')} {n.sourceVersion.slice(0, 8)}
                </small>
              )}
            </button>
            {(['question', 'text'] as const).map((part) => {
              if (!n[part]) return null
              const item = chosen.find((s) => s.noteId === n.id && s.part === part)
              const name = part === 'question' ? tr('私注问题') : tr('批注')
              const page = tr(' · 第 {page} 页').replace('{page}', String(n.page))
              const submitLabel =
                part === 'question'
                  ? tr('提交问题{page}').replace('{page}', page)
                  : tr('提交批注{page}').replace('{page}', page)
              const excerptLabel =
                part === 'question'
                  ? tr('提交的问题片段{page}').replace('{page}', page)
                  : tr('提交的批注片段{page}').replace('{page}', page)
              return (
                <div key={part}>
                  <label className="desk-check">
                    <input
                      type="checkbox"
                      aria-label={submitLabel}
                      checked={!!item}
                      disabled={!item && chosen.length >= 12}
                      onChange={() =>
                        setChosen(
                          item
                            ? chosen.filter((s) => s !== item)
                            : [...chosen, { noteId: n.id, noteVersion: n.version, part, value: n[part] }],
                        )
                      }
                    />
                    <span>
                      <b>{name}</b>　{n[part]}
                    </span>
                  </label>
                  {item && (
                    <>
                      <textarea
                        aria-label={excerptLabel}
                        rows={2}
                        value={item.value}
                        aria-invalid={!exact(item)}
                        onChange={(e) =>
                          setChosen(chosen.map((s) => (s === item ? { ...s, value: e.target.value } : s)))
                        }
                      />
                      <p className={exact(item) ? 'desk-caption' : 'desk-caution'}>
                        {exact(item)
                          ? tr('可以删去前后文字，只提交其中一段。')
                          : item.noteVersion !== n.version
                            ? tr('私注已有新版，请取消勾选并重新核对。')
                            : tr('请保留原文中连续的 1–4000 字，不能改写或留空。')}
                      </p>
                    </>
                  )}
                </div>
              )
            })}
          </div>
        ))}
        {chosen.length === 12 && <p className="desk-caption">{tr('每次最多提交 12 项。')}</p>}
        {chosen.some((s) => !selectedNote(s)) && (
          <button className="secondary" onClick={() => setChosen([])}>
            {tr('私注来源已变更，清空选择')}
          </button>
        )}
      </section>

      {readingSelections.length > 0 && (
        <section className="desk-rule" aria-label={tr('领读交接')}>
          <div className="desk-line">
            <h3>{tr('领读交接')}</h3>
            <span className="desk-caption">
              {tr('已选 {count} 段').replace('{count}', String(readingSelections.length))}
            </span>
            <div className="grow" />
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                setReadingSelections([])
                setReadingRequired([])
              }}
            >
              {tr('移除全部领读交接')}
            </button>
          </div>
          <p className="desk-caption">
            {tr(
              '总管和普通成员会收到所选领读段落及出处；独立初读者不会提前收到这些段落。不含私注或其他未选节。',
            )}
          </p>
          {!readingGrantsCovered && (
            <p className="desk-caution" role="alert">
              {tr(
                '当前授权范围未覆盖所选领读段落对应的全部原始材料页段，系统不会自动扩大授权。请手动调整授权范围或移除领读交接。',
              )}{' '}
              {readingRequired
                .map(
                  (g) =>
                    (documents.find((d) => d.id === g.sourceId)?.name ?? g.name ?? g.sourceId) +
                    ' ' +
                    pageList(g.ranges),
                )
                .join(tr('、'))}
            </p>
          )}
          {!supportsReadingSelections && (
            <p className="desk-caution" role="alert">
              {tr('当前服务暂不支持领读交接，请移除后再生成计划。')}
            </p>
          )}
          {readingSelections.map((s, idx) => (
            <div
              key={`${s.readingId}:${s.revision}:${s.nodeId}:${s.sectionIndex}:${idx}`}
              className="desk-pick"
            >
              <div className="desk-line">
                <span className="desk-caption">
                  {tr('领读 {id} · 版本 {revision} · 节点 {node} · 第 {section} 节')
                    .replace('{id}', s.readingId)
                    .replace('{revision}', String(s.revision))
                    .replace('{node}', s.nodeId)
                    .replace('{section}', String(s.sectionIndex + 1))}
                  {s.originNumbers?.length
                    ? ' · ' + tr('材料 {numbers}').replace('{numbers}', s.originNumbers.join(tr('、')))
                    : ''}
                </span>
                <div className="grow" />
                <button
                  type="button"
                  className="text-btn"
                  aria-label={tr('移除领读交接 {index}').replace('{index}', String(idx + 1))}
                  onClick={() => {
                    const next = readingSelections.filter((_, j) => j !== idx)
                    setReadingSelections(next)
                    if (!next.length) setReadingRequired([])
                  }}
                >
                  {tr('移除')}
                </button>
              </div>
              <p className="desk-quote">{s.value}</p>
            </div>
          ))}
        </section>
      )}

      <section className="desk-rule">
        <div className="desk-line">
          <h3>
            <Users />
            {tr('研究方式')}
          </h3>
          <div className="desk-toggle" role="group" aria-label={tr('研究方式')}>
            <button aria-pressed={!deep} onClick={() => pickMode('standard')}>
              {tr('精简')}
            </button>
            <button aria-pressed={deep} onClick={() => pickMode('deep')}>
              {tr('深度')}
            </button>
          </div>
        </div>
        <p className="desk-caption">
          {deep
            ? tr('深度研究至少需要两名协作者。')
            : !members.length
              ? tr('仅总管参与，适合核对一个明确的问题。')
              : tr('由总管整理所选成员的初读结果。')}
          {truncated && tr('分工取证先读首批 4 页和交接出处。若要判断整体，可安排独立初读。')}
        </p>
        <details open={deep}>
          <summary>
            {tr('协作者与独立初读 · 已选 {count} 人').replace('{count}', String(members.length))}
          </summary>
          {readers.map((m) => (
            <label key={m} className="desk-check">
              <input
                type="checkbox"
                checked={members.includes(m)}
                disabled={members.length === 3 && !members.includes(m)}
                onChange={(e) =>
                  setMembers(e.target.checked ? [...members, m] : members.filter((v) => v !== m))
                }
              />
              {m} · {practice ? tr('演示') : memberModel(m) || tr('模型未确认')}
            </label>
          ))}
          {members.length === 3 && <p className="desk-caption">{tr('每次最多选择 3 名协作者。')}</p>}
          {!readers.length && (
            <p className="desk-caption">{tr('没有可用的协作者，精简研究仍可由总管独自完成。')}</p>
          )}
          {!practice && ready && readers.length < 3 && (
            <button className="text-btn" onClick={createReader}>
              <Plus />
              {tr('添加协作者')}
            </button>
          )}
          {missing && <p className="desk-caution">{tr('成员或模型已经变化，请重新选择。')}</p>}
          <label className="desk-check">
            <input
              type="checkbox"
              aria-label={tr('独立初读')}
              checked={independent}
              disabled={!members.length}
              onChange={(e) => setPreference(e.target.checked)}
            />
            {tr('独立初读')}
            {members.length ? ' · ' + members[0] : tr(' · 先选择一名协作者')}
          </label>
          {independent && (
            <>
              {pairAvailable && (
                <label className="desk-check">
                  <input type="checkbox" checked={twoReaders} onChange={(e) => setBoth(e.target.checked)} />
                  {tr('也让 {member} 单独初读，两份记录先封存再对照').replace('{member}', members[1])}
                </label>
              )}
              {twoReaders && !practice && (
                <label className="desk-check">
                  <input
                    type="checkbox"
                    checked={differentModels}
                    onChange={(e) => setHeterogeneous(e.target.checked)}
                  />
                  {tr('要求两位初读者使用不同模型')}
                </label>
              )}
              {sameModel && !practice && (
                <p className={differentModels ? 'desk-caution' : 'desk-caption'}>
                  {tr('两位初读者使用相同模型。')}
                  {differentModels ? tr('请先更换成员或模型。') : tr('输入分开，误判可能相关。')}
                </p>
              )}
              <label className="desk-field">
                {tr('中性主题')}
                <input
                  value={topic}
                  maxLength={1000}
                  onChange={(e) => setTopic(e.target.value)}
                  placeholder={tr('不含预设判断或私注')}
                />
              </label>
              <p className="desk-caption">
                {practice
                  ? tr('演示只展示分工，不会实际请求模型选页。')
                  : tr('成员先看中性主题与授权目录，各自最多选 32 页再初读。原题、私注和他人初稿暂不提供。')}
                {!full && tr('只能在授权页内判断。')}
                {!practice && memberModel(members[0]) === model && tr('同一模型，分开初读，误判可能相关。')}
              </p>
            </>
          )}
        </details>
      </section>
      {supportsNative && !practice && (
        <section className="desk-rule">
          <div className="desk-line">
            <label>
              {tr('调度引擎')}
              <select
                aria-label={tr('调度引擎')}
                value={engine}
                onChange={(e) => {
                  setDowngradeError('')
                  update('engine')(e.target.value as '' | 'native')
                }}
              >
                <option value="">{tr('研究台默认调度')}</option>
                <option value="native">{tr('原生调度')}</option>
              </select>
            </label>
            {useNative && (
              <label>
                {tr('审批策略')}
                <select
                  aria-label={tr('审批策略')}
                  value={planApproval ? 'manual' : 'auto'}
                  onChange={(e) => {
                    setDowngradeError('')
                    update('planApproval')(e.target.value === 'manual')
                  }}
                >
                  <option value="manual">{tr('每步手动审批')}</option>
                  <option value="auto">{tr('范围内自动执行')}</option>
                </select>
              </label>
            )}
          </div>
          {useNative && (
            <>
              <p className="desk-caption">
                {tr(
                  '原生调度使用默认研究方法与模型参数，不含独立初读，需开启定向补证并勾选全部已配置协作者。',
                )}
              </p>
              {!fields.allowSupplement && (
                <label className="desk-check">
                  <input
                    type="checkbox"
                    checked={fields.allowSupplement}
                    onChange={(e) => update('allowSupplement')(e.target.checked)}
                  />
                  {tr('开启定向补证以启用原生调度')}
                </label>
              )}
              {readers.length <= 3 && readers.length >= nativeMinMembers && nativeMissingMembers && (
                <button className="text-btn" onClick={() => setMembers([...readers])}>
                  {tr('勾选全部已配置协作者')}
                </button>
              )}
            </>
          )}
        </section>
      )}
      {supportsMarket && !practice && (
        <MethodPicker w={workspace} members={members.slice(coldCount)} value={method} onChange={setMethod} />
      )}
      <section className="desk-rule">
        <h3>{tr('接收人及用量')}</h3>
        {custom && model && (
          <details className="model-limits">
            <summary>{tr('本次研究的上下文窗口和推理强度')}</summary>
            <GenerationFields
              caps={custom[model]}
              value={fields.generationSettings}
              inherited={prefs?.generationSettings}
              onChange={update('generationSettings')}
            />
            <p className="desk-caption">
              {tr(
                '本次调整优先于项目与成员偏好。异模型有不同上限，可为下方成员单独调整。推理和正文可能共用输出额度。',
              )}
            </p>
          </details>
        )}
        {recipients.map(({ name, label, ref, address, issue, source, settings: spec }, i) => (
          <div key={name}>
            <p>
              {label} · {practice && i === 0 ? tr('演示') : modelLabel(setup, ref) || tr('未连接模型')}
              {i > 0 && (
                <>
                  {' '}
                  {i <= coldCount
                    ? tr('· 独立初读')
                    : deep && i === members.length
                      ? tr('· 批判复核')
                      : tr('· 分工取证')}
                </>
              )}
            </p>
            {!practice && ref && (
              <p className="desk-caption">
                {address ? tr('服务地址 {address}').replace('{address}', address) : tr('服务地址未提供')}
              </p>
            )}
            {custom && ref && (
              <details className="model-limits">
                <summary>
                  {label} · {profileText(spec)}
                  {custom[ref]?.researchDefault === 'low' &&
                    (!spec.reasoning || spec.reasoning === 'auto') &&
                    tr('（低）')}
                </summary>
                <GenerationFields
                  caps={custom[ref]}
                  label={label + ' '}
                  value={fields.rolesGeneration?.[roleKey(name)]}
                  inherited={source}
                  onChange={(setting) =>
                    update('rolesGeneration')((old) => ({ ...old, [roleKey(name)]: setting }))
                  }
                />
              </details>
            )}
            {issue && <p className="desk-caution">{issue}</p>}
          </div>
        ))}
        {validPages && (
          <p className="desk-caption">
            {materials
              .map((g, i) =>
                tr('材料 {number} · {name} · 允许查阅 {pages}')
                  .replace('{number}', String(i + 1))
                  .replace(
                    '{name}',
                    i === 0 ? doc.name : (documents.find((d) => d.id === g.sourceId)?.name ?? ''),
                  )
                  .replace('{pages}', pageList(g.ranges)),
              )
              .join(' / ')}
            {!other.length && ' · ' + tr('首次选入') + ' ' + excerpt(ranges)}
            {tr('。总管可收到所有授权页的文字或选段。交稿后可查正文、出处和未决问题。')}
          </p>
        )}
        {chosen.filter(exact).map((s) => (
          <p className="desk-quote" key={s.noteId + s.part}>
            {tr('交给总管{members} · 第 {page} 页 · 私注第 {version} 版 · {part}')
              .replace(
                '{members}',
                members.length > (twoReaders ? 2 : Number(independent)) ? tr('及普通成员') : '',
              )
              .replace('{page}', String(selectedNote(s)!.page))
              .replace('{version}', String(selectedNote(s)!.version))
              .replace('{part}', s.part === 'text' ? tr('批注') : tr('私注问题'))}{' '}
            {s.value}
          </p>
        ))}
        {readingValid && readingSelections.length > 0 && (
          <p className="desk-caption">
            {tr('领读交接 {count} 段：交给总管{members}，独立初读者不会提前收到。')
              .replace('{count}', String(readingSelections.length))
              .replace(
                '{members}',
                members.length > (twoReaders ? 2 : Number(independent)) ? tr('及普通成员') : '',
              )}
          </p>
        )}
        {practice ? (
          <p className="desk-caption">{tr('固定演示 · 0 次模型调用')}</p>
        ) : ready ? (
          <>
            <label className="desk-field">
              {tr('本次调用上限')}
              <input
                type="number"
                min={minimum}
                max={5000}
                step={1}
                value={limit}
                placeholder={tr('{minimum}–5000 次，必填').replace('{minimum}', String(minimum))}
                onChange={(e) => setLimit(e.target.value)}
              />
            </label>
            <p className={limit && !validLimit ? 'desk-caution' : 'desk-caption'}>
              {tr('本次至少需要 {minimum} 次调用。').replace('{minimum}', String(minimum))}
              {coldCount > 0 && tr('其中 {count} 次用于独立选页。').replace('{count}', String(coldCount))}
              {tr('批准后，所列模型可接收授权内容，所有成员共用上限。实际费用取决于服务商。')}
            </p>
            {allowControl &&
              members.length > coldCount + Number(deep) &&
              materials.some((g) => size(g.ranges) > 4) && (
                <label className="desk-check">
                  <input
                    type="checkbox"
                    checked={fields.allowSupplement}
                    onChange={(e) => update('allowSupplement')(e.target.checked)}
                  />
                  {tr('允许取证成员在预算内追加一次定向补证，保留交稿所需额度。')}
                </label>
              )}
            <button className="text-btn" onClick={() => setLimit(String(minimum))}>
              {tr('填写最低上限 · {minimum} 次').replace('{minimum}', String(minimum))}
            </button>
          </>
        ) : (
          <button className="secondary" onClick={settings}>
            {tr('连接模型')}
          </button>
        )}
      </section>
      {editing && (
        <div className="desk-caution">
          {tr('保存后旧计划失效，新版本需重新批准。')}
          {[
            question !== editing.question && tr('研究问题'),
            JSON.stringify(materials) !==
              JSON.stringify(grants(editing).map((g) => ({ sourceId: g.sourceId, ranges: g.ranges }))) &&
              tr('材料及页段'),
            custom &&
              (JSON.stringify(fields.generationSettings) !== JSON.stringify(editing.generationSettings) ||
                JSON.stringify(roleSettings) !== JSON.stringify(editing.rolesGeneration)) &&
              tr('窗口或推理设置'),
            editing.limit !== +limit && !practice && tr('调用上限'),
            (editing.model !== model ||
              editing.mode !== mode ||
              editing.independent !== independent ||
              JSON.stringify(editing.members) !== JSON.stringify(members)) &&
              tr('模型或分工'),
            JSON.stringify(editing.chosen.map((v) => v.value)) !==
              JSON.stringify(chosen.map((v) => v.value)) && tr('共读交接'),
            JSON.stringify(
              (editing.readingSelections ?? []).map(
                ({ readingId, revision, nodeId, sectionIndex, value }) => ({
                  readingId,
                  revision,
                  nodeId,
                  sectionIndex,
                  value,
                }),
              ),
            ) !==
              JSON.stringify(
                readingSelections.map(({ readingId, revision, nodeId, sectionIndex, value }) => ({
                  readingId,
                  revision,
                  nodeId,
                  sectionIndex,
                  value,
                })),
              ) && tr('领读交接'),
            (editing.method?.id !== method?.id || editing.method?.version !== method?.version) &&
              tr('研究方法'),
            supportsNative &&
              (editing.driver === 'native' || editing.engine === 'native' ? 'native' : '') !== engine &&
              tr('调度引擎'),
            supportsNative &&
              engine === 'native' &&
              (editing.planApproval ?? false) !== planApproval &&
              tr('审批策略'),
          ]
            .filter(Boolean)
            .join(tr('、')) || tr('请核对本次计划')}
          {tr('。')}
        </div>
      )}
      {downgradeError && (
        <p className="desk-caution" role="alert">
          {downgradeError}
        </p>
      )}
      <div className="desk-line desk-actions">
        <span className="desk-caption" role="status">
          {problem ?? tr('在本机生成计划，不调用模型。')}
        </span>
        <button className="primary" disabled={!!problem} onClick={plan}>
          {tr('生成计划')}
          <ArrowRight />
        </button>
      </div>
    </fieldset>
  )
}

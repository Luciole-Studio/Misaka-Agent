import { TeamBoard } from './TeamBoard'
import { version as desktopVersion } from '../../../package.json'
import { GlobalSearch } from './GlobalSearch'
import { ResearchGraph } from './ResearchGraph'
import { GoalPanel } from './GoalPanel'
import { GoalStatusBar } from './GoalStatusBar'
import {
  parseGoalCommand,
  validateAndBuildGoalScope,
  type Goal,
  type GoalsResponse,
  type PageSelection,
} from './goalHelpers'
import { Feedback, FeedbackButton } from './Feedback'
import { ActionCard } from './ActionCard'
import type { Item } from './CommandMenu'
import type { MethodChoice } from './Marketplace'
import { Bundles } from './Bundles'
import { LinkedProject } from './LinkedProject'
import { LanguagePicker } from './LanguagePicker'
import { useLocale, tr } from './locale'
import { useChatCards, ConversationCard, localOutline } from './ConversationCard'
import { QuickControls, GenerationDialog, UsageLine, profileText } from './GenerationControls'
import { modelLabel } from './api'
import type { ContextUsage, Generation } from './api'
import { useEffect, useRef, useState, useMemo } from 'react'
import {
  ArrowRight,
  ArrowLeft,
  NotebookPen,
  UserRound,
  History,
  FolderPlus,
  Palette,
  Ellipsis,
  MessageSquareText,
  Settings as Cog,
  Settings2,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Clipboard,
  Compass,
  Download,
  FileText,
  FolderOpen,
  Globe,
  HelpCircle,
  Inbox,
  LibraryBig,
  LoaderCircle,
  MessageCircle,
  Pause,
  Plus,
  Search,
  SlidersHorizontal,
  SquarePen,
  Workflow,
  Target,
  X,
  Play,
  FilePlus2,
  CloudOff,
  Archive,
  ArchiveRestore,
  GitBranch,
  ListFilter,
  SlidersVertical,
  Trash2,
} from 'lucide-react'
import {
  api,
  splitReference,
  err,
  friendlyError,
  paths,
  refresh,
  url,
  id,
  saveBlob,
  can,
  ServiceError,
  useGet,
  useSession,
  useQuestions,
  stepIssue,
  stepProvider,
  cache,
  type ErrorAction,
  type Workspace,
  type Material,
  type Mode,
  type Session,
  type Message,
  type Setup,
  type TextAnchor,
  type Hello,
  type WorkspaceData,
  type SourceData,
  type SessionsData,
  type StudiesData,
  type Receipt,
  type Action,
  type ActionResult,
  type ActionParametersValues,
} from './api'
import {
  readingActionSeed,
  researchGraphActionSeed,
  researchGraphReceipt,
  teamActionReceipt,
  teamActionSeed,
  type ResearchGraphActionSeed,
  type TeamActionSeed,
} from './actionContract'
import { ProjectFolder, examplesIcons } from './NavigationIcons'
import { MisakaLogo } from './community/MisakaLogo'
import { PrivateCopies } from './desk/Copies'
import { Marketplace, SkillPicker } from './Marketplace'
import { Projects, StartHere, useProjects } from './Home'
import { SettingsCenter, workspaceSetup, useWorkspacePreferences } from './SettingsCenter'
import { AppBar, LayoutSwitch, Tool, Menu } from './Chrome'
import { Appearance } from './Appearance'
import { examples } from './examples'
import { Composer, NextMessage } from './Composer'
import { BranchDialog, ConversationInfo, Methods, ProjectSearch, useArchive } from './Workbench'
import { RichText } from './RichText'
import { Dialog, Reader, ProjectDialog, Library, AskCard, Alert } from './Panels'
import { StudyPage } from './Study'
import { ResearchDesk, type DeskLaunch } from './desk/ResearchDesk'
import { statuses, useDeskState } from './desk/service'
import { ResearchStatusBadge } from './community/ResearchStatusBadge'

type Modal =
  | 'goals'
  | 'graph'
  | 'global'
  | 'team'
  | 'native'
  | 'links'
  | 'bundles'
  | 'feedback'
  | 'settings'
  | 'manage'
  | 'market'
  | 'appearance'
  | 'project'
  | 'library'
  | 'search'
  | 'studies'
  | 'pair'
  | 'inbox'
  | 'confirm'
  | 'tips'
  | 'demo'
  | 'projects'
  | 'methods'
  | 'thinking'
  | 'skills'
  | 'context'
  | 'conversationCard'
  | 'branch'
  | null
type View = { kind: 'home' | 'session' | 'study' | 'example' | 'desk'; id: string }
const home: View = { kind: 'home', id: '' }
const blankSetup: Setup = {
  configured: false,
  provider: '',
  model: '',
  providers: [],
  sisters: [],
  coordinatorModel: '',
}
const empty: Workspace = { id: '', name: '', createdAt: '' }
const qstring = (s: string) => s.replace(/\s+/g, ' ').trim()
const sample = (k: number, n: number) => 'example-' + k + '-' + n
import {
  markdownNote,
  resolveReceipt,
  pendingStudy,
  credentialInDraft,
  getState as recordDraft,
  writeState as setDraft,
  persistPending,
} from './recovery'
const localRead = (key: string) => recordDraft('misaka:' + key)
const localWrite = (key: string, s: string) => setDraft('misaka:' + key, s)
const receiptFor = (rid: string) => api.get<Receipt>('/receipts/' + url(rid))
function samples(i: number): Message[] {
  const ex = examples[i]
  return [
    { role: 'user', text: ex.prompt },
    { role: 'assistant', text: ex.answer, sourceIds: ex.docs.map((_, k) => sample(i, k)) },
  ]
}
const coordinatorRole = '总管'
const coordinatorMethods = (methods: MethodChoice[]) => methods.filter((m) => m.role === coordinatorRole)
export function App({ hello, demo, exit }: { hello: Hello; demo: boolean; exit: () => void }) {
  const [narrow, setNarrow] = useState(() => window.innerWidth < 820)
  useEffect(() => {
    const media = window.matchMedia('(max-width:819px)')
    const update = () => {
      setNarrow(media.matches)
      setNav(false)
    }
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])
  const [fold, collapse] = useState(() => localRead('sidebar') === 'closed'),
    [nav, setNav] = useState(false)
  const [choice, choose] = useState(() => (demo ? '' : localRead('workspace')))
  const [modal, setModal] = useState<Modal>(null)
  const [goalCommand, setGoalCommand] = useState('')
  const [linkedGoal, setLinkedGoal] = useState<string>()
  const [marketTab, setMarketTab] = useState<string>()
  const [branch, setBranch] = useState<Message>()
  const [consent, authorize] = useState('')
  const show = (item: Modal) => {
    if (item) setNav(false)
    if (item !== 'branch') setBranch(undefined)
    if (item !== 'confirm') authorize('')
    if (item !== 'goals') setLinkedGoal(undefined)
    setModal(item)
  }
  const [focused, focus] = useState<View>(() => {
    if (demo) return home
    try {
      const v = JSON.parse(localRead('view'))
      return v &&
        (['session', 'study'].includes(v.kind) ||
          (v.kind === 'desk' && hello.capabilities.includes('desk') && v.id === localRead('workspace')))
        ? v
        : home
    } catch {
      return home
    }
  })
  const [peek, look] = useState<{ source: string; page: number; back: boolean; anchor?: TextAnchor }>()
  const [deskLaunch, setDeskLaunch] = useState<DeskLaunch>({})
  const [toast, say] = useState<{ text: string; bad: boolean; action?: ErrorAction }>()
  const [busy, loading] = useState(false),
    [uploading, upload] = useState(false),
    [live, online] = useState(true)
  const [picked, pick] = useState<string[]>([]),
    [mode, setMode] = useState<Mode>()
  const [pairing, pair] = useState(''),
    [over, drag] = useState(false)
  const [resume, setResume] = useState<string>('')
  const drawer = useRef<HTMLInputElement>(null),
    timer = useRef<number>(0),
    lock = useRef(false),
    scroll = useRef<HTMLDivElement>(null)
  const notice = (text: string, bad = false, action?: ErrorAction) => {
    clearTimeout(timer.current)
    say({ text, bad, action })
    timer.current = window.setTimeout(() => say(undefined), bad || action ? 6500 : 3200)
  }
  const noticeError = (e: unknown) => {
    const info = friendlyError(e)
    notice(info.text, true, info.action)
  }
  const close = () => {
    setFirstSection('models')
    setLcmSession('')
    setMarketTab(undefined)
    show(null)
  }
  const current = focused.kind,
    sampleIndex = Number(focused.id)
  const caps = (feature: string) => !demo && hello.capabilities.includes(feature)
  const workspaces = useGet<WorkspaceData>(paths.projects, caps('workspaces'))
  const projects = useProjects(workspaces.data?.workspaces ?? [], caps('drafts'))
  const project = projects.find((p) => p.id === choice) || projects[0] || empty
  const projectName = project === empty || !project.name ? tr('我的书房') : project.name
  const w = project.id
  const settingsPath = workspaceSetup(w, caps('preferences'))
  const status = useGet<Setup>(settingsPath, caps('setup'))
  const setup = status.data || blankSetup
  useWorkspacePreferences(setup.preferences)
  const started = useRef(false)
  useEffect(() => {
    if (started.current || !status.data || workspaces.isLoading) return
    started.current = true
    if (setup.preferences?.openLast === false) setView(home, 'reset')
  }, [status.data, workspaces.isLoading])
  const sources = useGet<SourceData>(paths.sources(w), !!w)
  const docs = useMemo(() => {
    const raw = sources.data?.materials || []
    return raw.map((d, i) =>
      raw.filter((o) => o.name === d.name).length < 2
        ? d
        : { ...d, name: d.name + ' (' + raw.slice(0, i + 1).filter((o) => o.name === d.name).length + ')' },
    )
  }, [sources.data])
  const selection = picked.map((id) => docs.find((d) => d.id === id)).filter(Boolean) as Material[]
  const list = useGet<SessionsData>(paths.sessions(w), !!w && caps('sessions'))
  const cards = useChatCards(w, list.data?.sessions || [], caps('drafts'))
  const sessions = cards.sessions
  const archive = useArchive(w)
  const recentChats = sessions.filter((s) => !archive.ids.has(s.id))
  const studiesQ = useGet<StudiesData>(paths.studies(w), !!w && caps('research'))
  const studies = studiesQ.data?.runs || []
  const goalsQ = useGet<GoalsResponse>('/goals?workspaceId=' + url(w), !!w && caps('goals') && !demo, 10000)
  const activeGoal = useMemo(() => {
    const items = goalsQ.data?.goals ?? []
    if (!items.length) return null
    return items.find((g) => g.id === goalsQ.data?.currentId) ?? items.find((g) => g.bound) ?? null
  }, [goalsQ.data])
  const supportsDesk = caps('desk') && caps('workspaces') && caps('reading')
  const desk = useDeskState(w, supportsDesk)
  const deskRuns = desk.data?.runs || []
  const plans = deskRuns.filter(
    (run) =>
      ['planned', 'stopped', 'interrupted'].includes(run.status) ||
      (run.status !== 'revoked' && run.pending.length > 0),
  )
  const asks = useQuestions(w, caps('sessions')).data?.interactions || []
  const approvals = studies.filter(pendingStudy)
  const pending = asks.length + approvals.length + plans.length
  const onSession = current === 'session'
  const sessionQ = useSession(focused.id, onSession && !!w && caps('sessions'))
  const active = sessionQ.data?.workspaceId === w ? sessionQ.data : undefined
  const posting = !!active && ['working', 'paused'].includes(active.state)
  const [checking, checkTurn] = useState('')
  const awaitingReceipt = onSession && (!!recordDraft('pending:' + focused.id) || checking === focused.id)
  const selectedMode = mode ?? (setup.configured && !setup.preferences?.localOnly ? 'input' : 'extract')
  const provider = setup.providers.find((p) => p.id === setup.provider)
  const setupIssue = setup.provider === stepProvider ? stepIssue(provider, setup.model) : ''
  const draftKey = 'draft:' + (w || 'new') + ':' + current + ':' + focused.id
  const choiceKey = draftKey.replace('draft:', 'choice:')
  const retiredChoiceKeys = useRef(new Set<string>())
  type PlanOptions = { methods: MethodChoice[]; members: string[]; deep: boolean }
  const [options, chooseOptions] = useState<{ key: string; options: PlanOptions }>()
  const planOptions = options?.key === draftKey ? options.options : { methods: [], members: [], deep: false }
  const { methods: selectedMethods, members: selectedMembers, deep } = planOptions
  function configure(delta: Partial<PlanOptions>) {
    chooseOptions({ key: draftKey, options: { ...planOptions, ...delta } })
  }
  const toSave = options?.key === draftKey ? planOptions : undefined
  const changing = useRef('')
  const [unresolved, pendingResearch] = useState('')
  const [restored, restore] = useState('')
  useEffect(() => {
    const fail = () => notice(tr('草稿包含受限内容或无法保存，离开前请另存。'), true)
    window.addEventListener('state-error', fail)
    return () => window.removeEventListener('state-error', fail)
  }, [])
  useEffect(() => {
    if (
      (!w && workspaces.isFetching) ||
      current === 'example' ||
      current === 'desk' ||
      retiredChoiceKeys.current.has(choiceKey) ||
      changing.current === choiceKey
    )
      return
    changing.current = choiceKey
    let saved: { mode?: Mode; sourceIds: string[]; options?: PlanOptions } = { sourceIds: [] }
    try {
      saved = JSON.parse(recordDraft(choiceKey) || 'null') || saved
    } catch {}
    pick(Array.isArray(saved.sourceIds) ? saved.sourceIds : [])
    const o = saved.options
    const valid =
      o &&
      Array.isArray(o.methods) &&
      o.methods.length <= 4 &&
      o.methods.every(
        (m) =>
          m &&
          typeof m.id === 'string' &&
          typeof m.version === 'string' &&
          typeof m.title === 'string' &&
          typeof m.role === 'string' &&
          typeof m.digest === 'string',
      ) &&
      Array.isArray(o.members) &&
      o.members.length <= 3 &&
      o.members.every((m) => typeof m === 'string') &&
      typeof o.deep === 'boolean'
    chooseOptions(valid && o ? { key: draftKey, options: o } : undefined)
    setMode(saved.mode)
    restore(choiceKey)
  }, [choiceKey, workspaces.isFetching])
  useEffect(() => {
    if (restored === choiceKey && current !== 'example' && current !== 'desk')
      setDraft(choiceKey, JSON.stringify({ mode, sourceIds: picked, options: toSave }))
  }, [restored, mode, picked, choiceKey, toSave])
  const [text, change] = useState(() => recordDraft(draftKey))
  const setText = (s: string) => {
    change(s)
    setDraft(draftKey, s)
  }
  useEffect(() => {
    change(recordDraft(draftKey))
  }, [draftKey])
  const [temporary, setTemporary] = useState<{ key: string; options: Generation }>()
  const modelKey = draftKey + ':' + setup.provider + '/' + setup.model
  const once = temporary?.key === modelKey ? temporary.options : {}
  const capability = setup.modelCapabilities?.[setup.provider + '/' + setup.model]
  const summaryModel = setup.preferences?.stageModels?.summary || setup.provider + '/' + setup.model
  const summaryCaps = setup.modelCapabilities?.[summaryModel]
  const localTarget = setup.preferences?.allowedLocalModel
  const [pickedAction, setPickedAction] = useState<{ id: string; parameters?: ActionParametersValues }>()
  const [teamSeed, setTeamSeed] = useState<TeamActionSeed>()
  const [searchSeed, setSearchSeed] = useState('')
  const [graphSeed, setGraphSeed] = useState<ResearchGraphActionSeed>()
  const [organizeTitle, setOrganizeTitle] = useState('')
  const [feedbackSeed, setFeedbackSeed] = useState<{
    title?: string
    steps?: string
    actual?: string
    expected?: string
    kind?: string
    category?: string
  }>()
  const [firstSection, setFirstSection] = useState<'models' | 'team' | 'data' | 'lcm'>('models')
  const [lcmSession, setLcmSession] = useState('')
  const [feedbackText, fillFeedback] = useState('')
  const [connectionsFirst, setConnectionsFirst] = useState(false)
  const [connection, setConnection] = useState<string>()
  const [contact, setContact] = useState<{ initial: 'task' | 'sister'; member?: string }>({ initial: 'task' })
  useLocale()
  useEffect(() => {
    const permit = status.data?.preferences
    void window.misakaDesktop
      ?.updates?.('network', !permit || permit.localOnly || permit.allowedLocalModel ? 'off' : 'on')
      .catch(() => {})
  }, [w, status.data])
  async function accessProject(kind: 'links' | 'feedback' | 'team' | 'goals') {
    if (lock.current || uploading) return
    lock.current = true
    try {
      await ensureWorkspace()
      show(kind)
    } catch (e) {
      noticeError(e)
    } finally {
      lock.current = false
    }
  }
  async function chooseAction(item: Item, remaining: string) {
    const key = item.id
    if (key === 'goal') {
      setGoalCommand('')
      setText(remaining)
      return accessProject('goals')
    }
    if (remaining !== text) setText(remaining)
    if (key === 'doc.verify' && !selection.length) {
      show('library')
      return
    }
    if (item.action && !['thinking', 'skill', 'bundles'].includes(key)) {
      setPickedAction({
        id: key,
        parameters:
          item.value && key === 'sister'
            ? { member: item.value }
            : item.value && key === 'task'
              ? { taskId: item.value }
              : undefined,
      })
      show('native')
      return
    }
    if (key.startsWith('read.')) {
      void openDesk({ readAction: key.slice(5), sourceIds: picked, sourceId: picked[0], question: remaining })
      return
    }
    switch (key) {
      case 'extract':
        setMode('extract')
        configure({ methods: [], members: [], deep: false })
        break
      case 'chat':
        setMode('input')
        configure({ members: [], deep: false })
        break
      case 'research':
      case 'research.deep':
        setMode('research')
        configure({ deep: key.endsWith('deep') })
        break
      case 'research.graph':
        if (!selection.length) {
          show('library')
          break
        }
        if (selectedMethods.length || selectedMembers.length) {
          notice(tr('并行研究独立选择协作者。请先移除已选方法和成员。'), true)
          break
        }
        if (blocked) {
          notice(tr('请核对材料和项目隐私设置。'), true)
          break
        }
        show('graph')
        break
      case 'doc.add':
        addFiles()
        break
      case 'doc.list':
        show('library')
        break
      case 'material': {
        const doc = docs.find((d) => d.id === item.value)
        if (doc) toggle(doc)
        break
      }
      case 'project': {
        const p = projects.find((p) => p.id === item.value)
        if (p) switchProject(p)
        break
      }
      case 'run':
        void openDesk({ runId: item.value })
        break
      case 'sister':
      case 'task':
        setContact({ initial: key, member: item.value })
        void accessProject('team')
        break
      case 'member': {
        const name = item.value!
        if (!selectedMembers.includes(name) && selectedMembers.length >= 3) {
          notice(tr('一份研究计划最多选择 3 名成员。'), true)
          break
        }
        configure({
          members: selectedMembers.includes(name)
            ? selectedMembers.filter((m) => m !== name)
            : [...selectedMembers, name],
        })
        setMode('research')
        break
      }
      case 'method': {
        const m = item.method!
        if (item.value === 'research') {
          configure({ methods: [m], members: m.role === '总管' ? selectedMembers : [m.role] })
          setMode('research')
          break
        }
        const list = selectedMethods.some((k) => k.id === m.id)
          ? selectedMethods.filter((k) => k.id !== m.id)
          : [...selectedMethods, m]
        if (list.length > 4) {
          notice(tr('一次对话最多组合 4 种方法。'), true)
          break
        }
        configure({ methods: list })
        if (selectedMode === 'extract') setMode('input')
        break
      }
      case 'doc.verify':
        if (!selection.length) {
          show('library')
          break
        }
        setPickedAction({ id: key })
        show('native')
        break
      case 'read':
        void openDesk({ sourceId: picked[0], sourceIds: picked })
        break
      case 'research.history':
        show('studies')
        break
      case 'search.all':
        show('global')
        break
      case 'board':
        show('manage')
        break
      case 'links':
        void accessProject('links')
        break
      case 'feedback':
        fillFeedback(credentialInDraft(remaining) ? '' : remaining)
        void accessProject('feedback')
        break
      case 'skill':
        if (lock.current || uploading) return
        lock.current = true
        try {
          await ensureWorkspace()
          show('skills')
        } catch (e) {
          noticeError(e)
        } finally {
          lock.current = false
        }
        break
      case 'bundles':
        void accessProjectForBundles()
        break
      case 'market':
        void market()
        break
      case 'connection':
      case 'connections':
        void market(true, item.value)
        break
      case 'thinking':
        show('thinking')
        break
      case 'models':
      case 'model.presets':
      case 'team':
      case 'settings':
      case 'maintenance':
        setFirstSection(
          key === 'team' || key === 'model.presets' ? 'team' : key === 'maintenance' ? 'data' : 'models',
        )
        show('settings')
        break
      case 'session.new':
        newSession()
        break
      case 'session.resume':
        show('search')
        break
      case 'session.organize':
        show('conversationCard')
        break
      case 'session.usage':
        show('context')
        break
      case 'session.copy': {
        const last = [...msg].reverse().find((m) => m.role === 'assistant')
        if (last) copy(last.text)
        else notice(tr('尚无回复。'))
        break
      }
      case 'appearance':
        show('appearance')
        break
      case 'help':
        tutorial()
        break
      default:
        if (key.startsWith('session.') && active) {
          setPickedAction({ id: key })
          show('native')
        }
    }
  }
  async function accessProjectForBundles() {
    if (lock.current || uploading) return
    lock.current = true
    try {
      await ensureWorkspace()
      show('bundles')
    } catch (e) {
      noticeError(e)
    } finally {
      lock.current = false
    }
  }
  const target = JSON.stringify([
    selectedMethods,
    text,
    summaryModel,
    summaryCaps?.fingerprint,
    setup.preferences?.stageGeneration?.summary,
    localTarget,
    once,
    capability?.fingerprint,
    setup.preferences?.generationSettings,
    w,
    active?.id,
    active?.revision,
    setup.provider,
    setup.model,
    provider?.baseUrl,
    picked,
    selection.map((d) => d.name),
    selectedMode,
  ])
  const blocked =
    !!setup.preferences?.localOnly ||
    !!(localTarget && (localTarget !== setup.provider + '/' + setup.model || localTarget !== summaryModel)) ||
    selection.some((d) => desk.data?.localOnly?.includes(d.id))
  const handoffChanged = consent !== target || !setup.configured || !!setupIssue || blocked
  const inExample = current === 'example'
  const title = inExample
    ? examples[sampleIndex]?.title
    : (active && cards.get(active.id).title) ||
      active?.title ||
      studies.find((s) => s.id === focused.id)?.question ||
      ''
  const msg = inExample ? samples(sampleIndex) : active?.messages || []
  const [multi, setMulti] = useState(false)
  const [outline, setOutline] = useState<HTMLDivElement | null>(null)
  const latestSource = useMemo(() => {
    const recent = active?.messages
      .slice()
      .reverse()
      .find((m) => m.role === 'assistant' && m.sourceIds?.length)
    if (!recent?.sourceIds?.length) return
    return (
      splitReference(recent.text, recent.sourceIds).find((p) => typeof p !== 'string') || {
        source: recent.sourceIds[0],
        page: 1,
      }
    )
  }, [active?.messages])
  const [history, remember] = useState<{ back: View[]; forward: View[] }>({ back: [], forward: [] })
  const setView = (v: View, direction: 'visit' | 'back' | 'forward' | 'reset' = 'visit') => {
    if (direction === 'reset') remember({ back: [], forward: [] })
    else if (v.id !== focused.id || v.kind !== current)
      remember((h) => {
        const back = [...h.back.slice(-49), focused]
        if (direction === 'back') return { back: h.back.slice(0, -1), forward: [...h.forward, focused] }
        return { back, forward: direction === 'forward' ? h.forward.slice(0, -1) : [] }
      })
    setMulti(false)
    if (!demo)
      localWrite(
        'view',
        v.kind === 'session' || v.kind === 'study' || v.kind === 'desk' ? JSON.stringify(v) : '',
      )
    focus(v)
    look(undefined)
    setNav(false)
    close()
    setResume('')
  }
  const openExample = (i: number) => setView({ kind: 'example', id: String(i) })
  const openSession = (id: string) => setView({ kind: 'session', id })
  const openRun = (id: string) => setView({ kind: 'study', id })
  const newSession = () => {
    if (current === 'home') {
      pick([])
      chooseOptions(undefined)
    }
    setView(home)
    requestAnimationFrame(() => document.querySelector('textarea')?.focus())
  }
  function switchProject(p: Workspace) {
    if (busy || uploading) return
    choose(p.id)
    localWrite('workspace', p.id)
    setView(home, 'reset')
  }
  const settings = () => {
    setLcmSession('')
    show(!caps('setup') ? 'demo' : 'settings')
  }
  const tutorial = () => {
    close()
    void openDesk({ tutorial: true })
  }
  const market = async (toConnections = false, connectionId?: string, initialTab?: string) => {
    if (!caps('market') || lock.current || uploading) return
    lock.current = true
    try {
      await ensureWorkspace()
      setConnectionsFirst(toConnections)
      setConnection(connectionId)
      setMarketTab(initialTab)
      show('market')
    } catch (e) {
      noticeError(e)
    } finally {
      lock.current = false
    }
  }
  const addFiles = () => (!caps('reading') ? show('demo') : drawer.current?.click())
  function read(source: string, page: number, anchor?: TextAnchor) {
    look({ source, page, anchor, back: modal === 'library' })
    close()
  }
  function toggle(d: Material) {
    if (picked.includes(d.id)) pick(picked.filter((i) => i !== d.id))
    else if (picked.length >= 12) notice(tr('每次最多选择 12 份材料'), true)
    else pick([...picked, d.id])
  }
  async function ensureWorkspace() {
    if (w) return w
    const p = await api.post<Workspace>(paths.projects, { name: tr('我的书房') })
    const nextDraftKey = draftKey.replace('draft:new:', 'draft:' + p.id + ':')
    const nextChoiceKey = choiceKey.replace('choice:new:', 'choice:' + p.id + ':')
    setDraft(nextDraftKey, text)
    setDraft(draftKey, '')
    setDraft(nextChoiceKey, JSON.stringify({ mode, sourceIds: picked, options: toSave }))
    setDraft(choiceKey, '')
    // The draft and choice were migrated above. Do not restore the stale
    // pre-upload choice again when the new workspace first renders.
    retiredChoiceKeys.current.add(choiceKey)
    changing.current = nextChoiceKey
    restore(nextChoiceKey)
    choose(p.id)
    localWrite('workspace', p.id)
    await refresh(paths.projects)
    return p.id
  }
  async function openDesk(launch: DeskLaunch = {}) {
    if (!supportsDesk) {
      notice(tr('请升级配套服务，设置本次调用上限后再新建研究。仍可查阅历史和本地原文。'), true)
      return
    }
    if (lock.current || uploading) return
    lock.current = true
    loading(true)
    try {
      const existing = w || (await workspaces.refetch({ throwOnError: true })).data?.workspaces[0]?.id
      const wid = existing || (await ensureWorkspace())
      choose(wid)
      localWrite('workspace', wid)
      setDeskLaunch(launch)
      setView({ kind: 'desk', id: wid })
    } catch (e) {
      noticeError(e)
    } finally {
      lock.current = false
      loading(false)
    }
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !modal) setNav(false)
      if (modal || !(e.metaKey || e.ctrlKey)) return
      if (e.key.toLowerCase() === 'k') {
        e.preventDefault()
        show('search')
      }
      if (e.key.toLowerCase() === 'o') {
        e.preventDefault()
        show('library')
      }
      if (e.shiftKey && e.key.toLowerCase() === 'n') {
        e.preventDefault()
        newSession()
      }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [modal, current, demo, w, focused.id])
  useEffect(() => {
    if (!w || demo) {
      online(true)
      return
    }
    const ac = new AbortController()
    let scheduled = 0,
      retry = 0,
      seq = 0
    const update = () => {
      window.clearTimeout(scheduled)
      scheduled = 0
      void refresh(
        paths.sessions(w),
        paths.questions(w),
        paths.sources(w),
        paths.studies(w),
        paths.session(focused.id),
        paths.study(focused.id),
      )
    }
    if (!caps('events')) {
      online(true)
      const poll = window.setInterval(update, 5000)
      return () => window.clearInterval(poll)
    }
    const connect = () =>
      api
        .watch(
          w,
          (e) => {
            if (e.serverInstanceId !== hello.serverInstanceId || (seq && e.sequence !== seq + 1)) {
              update()
            } else if (!scheduled) scheduled = window.setTimeout(update, 130)
            seq = e.sequence
          },
          () => {
            online(true)
            update()
          },
          ac.signal,
        )
        .catch((e) => {
          if (e instanceof ServiceError && e.status === 401) void refresh(paths.projects, paths.setup)
        })
        .finally(() => {
          if (!ac.signal.aborted) {
            online(false)
            retry = window.setTimeout(connect, 2500)
          }
        })
    void connect()
    return () => {
      ac.abort()
      clearTimeout(scheduled)
      clearTimeout(retry)
    }
  }, [w, focused.id])
  useEffect(() => {
    if (!posting || !active) return
    const t = window.setInterval(() => {
      void refresh(paths.session(active.id), paths.questions(w))
    }, 1400)
    return () => clearInterval(t)
  }, [posting, active?.id, w])
  useEffect(() => {
    if (!peek) scroll.current?.scrollTo({ top: 0 })
  }, [focused.id, current])
  useEffect(() => {
    const el = scroll.current
    if (el && active && !peek && (el.scrollHeight - el.scrollTop - el.clientHeight < 240 || msg.length <= 2))
      el.scrollTo({ top: el.scrollHeight })
  }, [active?.preview, msg.length])
  async function uploadFiles(files: File[]) {
    if (!files.length || uploading) return
    if (!caps('reading')) {
      show('demo')
      return
    }
    upload(true)
    const results: Material[] = [],
      failures: string[] = []
    try {
      const workspace = await ensureWorkspace()
      for (const f of files) {
        if (f.size > 32 * 1024 * 1024 || !f.name.match(/\.(pdf|md|txt)$/i)) {
          failures.push(tr('{file} 仅支持 32 MB 以内的 PDF、MD、TXT').replace('{file}', f.name))
          continue
        }
        try {
          const material = await api.file(paths.sources(workspace), f)
          results.push(material)
        } catch (e) {
          failures.push(f.name + ' · ' + err(e))
        }
      }
      await refresh(paths.sources(workspace))
      const restrictedIds = new Set(desk.data?.localOnly ?? [])
      const autoPickable = results
        .filter((d) => !restrictedIds.has(d.id) && !d.needsOcr)
        .map((d) => d.id)
      let skippedByCap = 0
      pick((old) => {
        const merged = [...new Set([...old, ...autoPickable])]
        skippedByCap = Math.max(0, merged.length - 12)
        return merged.slice(0, 12)
      })
      const skippedRestricted = results.filter((d) => restrictedIds.has(d.id)).length
      const hasOcr = results.some((d) => d.needsOcr)
      if (failures.length) {
        const prefix = results.length
          ? tr('已导入 {count} 份材料').replace('{count}', String(results.length)) + ' · '
          : ''
        notice(prefix + failures.slice(0, 3).join(' · '), true)
      } else if (hasOcr && skippedByCap > 0)
        notice(
          tr('已导入 {count} 份材料，已自动选中前 12 份，其余已存入材料库').replace(
            '{count}',
            String(results.length),
          ) +
            ' · ' +
            tr('扫描件需要文字识别'),
          false,
          'library',
        )
      else if (hasOcr)
        notice(
          tr('已导入 {count} 份材料，扫描件需要文字识别').replace('{count}', String(results.length)),
          false,
          'library',
        )
      else if (skippedByCap > 0)
        notice(
          tr('已导入 {count} 份材料，已自动选中前 12 份，其余已存入材料库').replace(
            '{count}',
            String(results.length),
          ),
        )
      else if (skippedRestricted > 0)
        notice(
          tr('已导入 {count} 份材料，受限材料未自动选中，可在材料库查看').replace(
            '{count}',
            String(results.length),
          ),
        )
      else notice(tr('已导入 {count} 份材料').replace('{count}', String(results.length)))
    } catch (e) {
      noticeError(e)
    } finally {
      upload(false)
    }
  }
  async function command(s: Session, action: string, body = '', sourceIds: string[] = []) {
    if (!can(hello, 'sessions', s.allowedActions, action))
      throw new Error(tr('当前状态不支持这项操作，请刷新后重试。'))
    const rid = id(),
      key = 'pending:' + s.id,
      turn = action === 'input' || action === 'extract'
    if (turn) await persistPending(key, rid)
    let receipt: Receipt
    try {
      receipt = await resolveReceipt(
        rid,
        () =>
          api.post<Receipt>(paths.session(s.id) + '/commands', {
            action,
            requestId: rid,
            ownerInstanceId: s.ownerInstanceId,
            revision: s.revision,
            text: body,
            sourceIds,
            ...(action === 'input'
              ? {
                  ...(selectedMethods.length ? { methods: selectedMethods } : {}),
                  expectedModel: setup.model,
                  expectedProvider: setup.provider,
                  ...(capability && caps('modelControls')
                    ? {
                        generationSettings: once,
                        expectedFingerprint: capability.fingerprint,
                        expectedSummaryFingerprint: summaryCaps?.fingerprint,
                      }
                    : {}),
                }
              : {}),
          }),
        receiptFor,
      )
    } catch (e) {
      if (turn) setDraft(key, '')
      void refresh(paths.setup)
      throw e
    }
    if (receipt.status === 'unknown') {
      throw new Error(tr('提交结果待核对，系统不会自动重发。'))
    }
    if (receipt.status === 'rejected') {
      if (turn) setDraft(key, '')
      void refresh(paths.setup)
      throw new Error(receipt.error || tr('请求未执行，请检查当前设置。'))
    }
    await refresh(paths.session(s.id), paths.sessions(s.workspaceId))
  }
  useEffect(() => {
    const rid = onSession ? recordDraft('pending:' + focused.id) : ''
    if (!rid || !active || busy) return
    checkTurn(focused.id)
    let canceled = false,
      t = 0
    const check = () =>
      receiptFor(rid)
        .then(async (r) => {
          if (canceled) return
          if (r.status === 'accepted') {
            t = window.setTimeout(check, 1350)
            return
          }
          if (r.status === 'unknown') {
            setResume(rid)
            return
          }
          setDraft('pending:' + focused.id, '')
          checkTurn('')
          setResume('')
          if (r.status === 'completed') {
            chooseOptions(undefined)
            setDraft(draftKey, '')
            change('')
          } else {
            change(recordDraft(draftKey))
            notice(r.error || tr('上次请求未完成，已恢复草稿。'), true)
            void refresh(paths.setup)
          }
          await refresh(paths.session(focused.id))
        })
        .catch(() => {
          if (!canceled) setResume(rid)
        })
    void check()
    return () => {
      canceled = true
      checkTurn('')
      clearTimeout(t)
    }
  }, [focused.id, busy, active?.state, !!active])
  useEffect(() => {
    if (!w) return
    let stale = false
    const key = 'research:' + w,
      rid = recordDraft(key)
    pendingResearch(rid)
    if (rid)
      receiptFor(rid)
        .then((r) => {
          if (stale || r.status === 'unknown' || r.status === 'accepted') return
          setDraft(key, '')
          pendingResearch('')
          if (r.runId && r.status === 'completed') {
            void refresh(paths.studies(w))
            openRun(r.runId)
          } else notice(tr('研究启动失败，请核对设置。'), true)
        })
        .catch(() => {})
    return () => {
      stale = true
    }
  }, [w])
  async function send(confirmed = false) {
    if (
      !text.trim() ||
      lock.current ||
      uploading ||
      awaitingReceipt ||
      posting ||
      (confirmed && handoffChanged)
    )
      return
    if (demo) {
      show('demo')
      return
    }
    if (credentialInDraft(text)) {
      notice(tr('草稿里可能有密钥。请移除后再继续。'), true)
      return
    }
    if (/^\/goal(?:\s|$)/i.test(text.trim())) {
      if (!caps('goals')) {
        notice(tr('当前服务没有开放这项功能。'), true)
        return
      }
      const rawGoal = text.trim().slice(5).trim()
      const parsed = parseGoalCommand(rawGoal)
      if (parsed.kind === 'create' && w && setup.configured && !setupIssue) {
        const blocked =
          desk.data && !desk.error ? (desk.data.localOnly ?? []) : docs.map((d) => d.id)
        const blockedSet = new Set(blocked)
        const eligible = docs.filter((d) => !blockedSet.has(d.id) && (d.sourceVersion?.trim() || ''))
        const preferred = picked.length
          ? eligible.filter((d) => picked.includes(d.id))
          : []
        const chosen = preferred.length ? preferred : eligible
        const quickSelections: Record<string, PageSelection> = {}
        for (const d of docs) {
          quickSelections[d.id] = {
            selected: chosen.some((item) => item.id === d.id),
            sourceVersion: d.sourceVersion?.trim() || '',
            first: '1',
            last: String(Math.max(1, d.pages || 1)),
          }
        }
        const scopeResult = validateAndBuildGoalScope({
          docs,
          blocked,
          selections: quickSelections,
          mode: 'standard',
          allowSupplement: true,
          setup,
          members: [],
          engine: '',
          memberFirstSourceIds: [],
        })
        if (scopeResult.scope) {
          lock.current = true
          try {
            const created = await api.post<Goal>('/goals', {
              workspaceId: w,
              requestId: id(),
              objective: parsed.objective,
              acceptance: [],
              budgetCap: 10,
              closeoutReserve: 2,
            })
            const bindRecipients = caps('goalModelBinding')
            const fingerprints =
              bindRecipients && setup.modelCapabilities
                ? Object.fromEntries(
                    scopeResult.scope.models
                      .map((ref) => [ref, setup.modelCapabilities?.[ref]?.fingerprint ?? ''])
                      .filter((entry): entry is [string, string] => entry[1].length === 64),
                  )
                : undefined
            await api.post<Goal>('/goals/' + url(created.id) + '/commands', {
              action: 'confirm',
              requestId: id(),
              expectedVersion: created.version,
              expectedAuthVersion: created.authVersion,
              authScope: {
                ...scopeResult.scope,
                ...(fingerprints &&
                Object.keys(fingerprints).length === scopeResult.scope.models.length
                  ? { modelFingerprints: fingerprints }
                  : {}),
                allowSupplement: true,
              },
              budgetCap: 10,
              closeoutReserve: 2,
            })
            setText('')
            void refresh('/goals?workspaceId=' + url(w))
            notice(tr('持续目标已启动，正在范围内自动推进。'))
            return
          } catch {
            // Fall back to GoalPanel so the user can review or retry cleanly.
          } finally {
            lock.current = false
          }
        }
      }
      setGoalCommand(rawGoal)
      await accessProject('goals')
      return
    }
    if (selectedMode === 'research') {
      if (selection.length !== picked.length) {
        notice(tr('有材料尚未加载或已变更，请核对材料库。'), true)
        return
      }
      if (selectedMethods.length > 1) {
        notice(tr('方法组合用于对话。研究计划请选一种方法。'), true)
        return
      }
      await openDesk({
        question: text,
        sourceId: selection[0]?.id,
        sourceIds: picked,
        planSeed: {
          mode: deep ? 'deep' : undefined,
          members: selectedMembers.length ? selectedMembers : undefined,
          method: selectedMethods[0],
        },
      })
      return
    }
    if (
      selectedMode === 'input' &&
      (selectedMembers.length || selectedMethods.some((m) => m.role !== '总管'))
    ) {
      notice(tr('已指定研究成员，请使用新建研究。'), true)
      return
    }
    if (!caps('sessions')) {
      notice(tr('当前服务没有开放这项功能。'), true)
      return
    }
    if (selectedMode === 'extract' && !selection.length) {
      show('library')
      return
    }
    if (selectedMode !== 'extract' && (!setup.configured || setupIssue)) {
      settings()
      return
    }
    if (selectedMode === 'input' && blocked) {
      notice(
        localTarget && !setup.preferences?.localOnly
          ? tr('此项目仅可使用指定本机模型。请核对对话、压缩摘要模型与材料权限。')
          : tr('项目或所选材料仅限本机阅读。请核对权限，或改用本地检索。'),
        true,
      )
      return
    }
    if (selection.length !== picked.length) {
      notice(tr('所选材料已变化，请到材料库重新选择。'), true)
      pick(selection.map((s) => s.id))
      return
    }
    if (selectedMode === 'input' && !confirmed) {
      authorize(target)
      show('confirm')
      return
    }
    close()
    loading(true)
    lock.current = true
    const draft = text
    let s = active
    try {
      const wid = await ensureWorkspace()
      if (!s)
        s = await api.post<Session>('/sessions', { workspaceId: wid, title: qstring(draft).slice(0, 45) })
      if (!active) {
        cache.setQueryData([paths.session(s.id)], s)
        setDraft('draft:' + wid + ':session:' + s.id, draft)
        setDraft(
          'choice:' + wid + ':session:' + s.id,
          JSON.stringify({ mode: selectedMode, sourceIds: picked, options: toSave }),
        )
        setDraft(draftKey, '')
        setDraft('draft:' + wid + ':home:', '')
        setDraft(choiceKey, '')
        const v: View = { kind: 'session', id: s.id }
        setView(v)
      }
      // Completion is reconciled against the originating session's receipt.
      // Navigation can change which draft is on screen before this resolves.
      await command(s, selectedMode, draft, picked)
      if (selectedMode === 'input') {
        setTemporary(undefined)
      }
    } catch (e) {
      noticeError(e)
      if (s) await refresh(paths.session(s.id), paths.sessions(s.workspaceId))
    } finally {
      lock.current = false
      loading(false)
    }
  }
  function exportNote() {
    const md = markdownNote(
      title,
      msg,
      (s) =>
        inExample
          ? examples[sampleIndex].docs[+s.split('-').at(-1)!]?.name
          : docs.find((d) => d.id === s)?.name || tr('未命名材料'),
      inExample,
    )
    saveBlob(
      new Blob([md], { type: 'text/markdown;charset=utf-8' }),
      (inExample ? title : 'Misaka-笔记-' + new Date().toISOString().slice(0, 10)) + '.md',
    )
  }
  function copy(text: string) {
    void navigator.clipboard
      .writeText(text)
      .then(() => notice(tr('已复制')))
      .catch(() => notice(tr('无法访问剪贴板，请选中文字复制。'), true))
  }
  function changeArchive(id: string) {
    const saved = archive.toggle(id)
    if (!saved) notice(tr('本机归档已满，请先恢复部分对话。'), true)
    else notice(archive.ids.has(id) ? tr('已恢复到最近对话') : tr('已在本机归档，可从搜索中恢复。'))
  }
  function focusComposer() {
    requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('.composer textarea')?.focus())
  }
  function appendPrompt(prompt: string) {
    const next = text ? text + '\n\n' + prompt : prompt
    close()
    if (next.length > 32000) {
      notice(tr('追加后将超过 32000 字符，请先缩短草稿。'), true)
      return
    }
    setText(next)
    if (selectedMode === 'extract' && supportsDesk) setMode('research')
    focusComposer()
  }
  async function createBranch(value: string, ids: string[]) {
    if (!active || !branch || !w || lock.current) return
    lock.current = true
    loading(true)
    try {
      const next = await api.post<Session>('/sessions', {
        workspaceId: w,
        title: (tr('分支 ·') + ' ' + active.title).slice(0, 100),
      })
      if (next.workspaceId !== w || !next.id || next.id === active.id || next.messages.length)
        throw new Error(tr('未能核对新对话，原稿仍保留。'))
      cache.setQueryData([paths.session(next.id)], next)
      setDraft('draft:' + w + ':session:' + next.id, value)
      setDraft(
        'choice:' + w + ':session:' + next.id,
        JSON.stringify({
          mode: branch.mode === 'extract' || !setup.configured ? 'extract' : 'input',
          sourceIds: ids,
        }),
      )
      void cards
        .save(next.id, { parent: active.id })
        .catch(() => notice(tr('对话已创建，分支关系未保存。'), true))
      openSession(next.id)
      void refresh(paths.sessions(w))
      focusComposer()
      notice(tr('已另开对话，草稿尚未发送。'))
    } catch (e) {
      void refresh(paths.sessions(w))
      throw e
    } finally {
      lock.current = false
      loading(false)
    }
  }
  async function carrySummary(value: string) {
    if (!active || !w) throw new Error(tr('请先打开一段对话。'))
    const next = await api.post<Session>('/sessions', {
      workspaceId: w,
      title: (tr('摘要 ·') + ' ' + active.title).slice(0, 120),
    })
    if (next.workspaceId !== w || !next.id || next.id === active.id || next.messages.length)
      throw new Error(tr('未能核对新对话，原稿仍保留。'))
    cache.setQueryData([paths.session(next.id)], next)
    setDraft('draft:' + w + ':session:' + next.id, value)
    await refresh(paths.sessions(w))
    openSession(next.id)
    close()
  }
  async function runClientAction(action: Action, parameters: ActionParametersValues) {
    const textValue = (name: string) =>
      typeof parameters[name] === 'string' ? (parameters[name] as string) : ''
    const ids = (name: string) =>
      Array.isArray(parameters[name])
        ? (parameters[name] as string[]).filter((item) => typeof item === 'string')
        : []
    const generation = (parameters.generationSettings as Generation | undefined) ?? {}
    const question = textValue('question') || textValue('text')
    const sourceIds = ids('sourceIds')
    switch (action.id) {
      case 'search.all':
        setSearchSeed(textValue('term'))
        show('global')
        return tr('已打开跨项目搜索；动作回执不代表已经执行搜索。')
      case 'extract':
        configure({ methods: [], members: [], deep: false })
        setMode('extract')
        setText(textValue('text'))
        pick(sourceIds)
        close()
        notice(tr('已填入本地检索，请核对后发送。'))
        return tr('已填入本地检索，尚未发送。')
      case 'chat': {
        const requested = textValue('model')
        const currentModel = setup.provider + '/' + setup.model
        if (requested && requested !== currentModel) {
          setFirstSection('models')
          show('settings')
          return tr('动作回执已登记；模型覆盖须先在设置中确认，未发送。')
        }
        setTemporary({ key: modelKey, options: generation })
        setMode('input')
        setText(textValue('text'))
        pick(sourceIds)
        close()
        notice(tr('已填入对话，请核对接收方后确认发送。'))
        return tr('已填入对话，尚未发送；模型调用仍须原有确认。')
      }
      case 'research':
      case 'research.deep':
        await openDesk({
          question,
          sourceId: sourceIds[0],
          sourceIds,
          planSeed: {
            mode: action.id === 'research.deep' ? 'deep' : undefined,
            limit: typeof parameters.maxCalls === 'number' ? parameters.maxCalls : undefined,
            outputLanguage: (parameters.outputLanguage ?? undefined) as 'zh-CN' | 'en' | 'ja' | undefined,
          },
        })
        return tr('已打开共读计划；调用上限、材料授权与模型仍在计划预览中确认。')
      case 'research.graph': {
        const seed = researchGraphActionSeed(parameters, setup.preferences?.limit ?? 0)
        setText(question)
        pick(sourceIds)
        setGraphSeed(seed)
        show('graph')
        return researchGraphReceipt(seed.mode, seed.outputLanguage)
      }
      case 'research.history':
        show('studies')
        return tr('已打开研究历史。')
      case 'board':
        show('manage')
        return tr('已打开项目与待办。')
      case 'links':
        await accessProject('links')
        return tr('已打开 CLI 项目连接；连接仍须原有授权。')
      case 'doc.add':
        addFiles()
        return tr('已打开导入入口，尚未导入。')
      case 'doc.list':
        show('library')
        return tr('已打开材料库。')
      case 'read':
      case 'read.overview':
      case 'read.reconstruct':
      case 'read.presuppose':
      case 'read.transform':
      case 'read.compare':
      case 'read.translate':
      case 'read.reread':
      case 'read.generate':
        await openDesk(readingActionSeed(action, parameters))
        return tr('已打开原文共读；材料授权、节点归属与版本校验仍在阅读预览中确认。')
      case 'market':
        await market()
        return tr('已打开插件市场。')
      case 'connections':
        await market(true, textValue('connectionId') || undefined)
        return tr('已打开资料连接；外部写入仍须专属确认。')
      case 'model.presets':
        setFirstSection('team')
        show('settings')
        return tr('已打开多模型预设。')
      case 'models':
        setFirstSection('models')
        show('settings')
        return tr('已打开模型与服务。')
      case 'task':
      case 'sister':
      case 'team': {
        const seed = teamActionSeed(action, parameters)
        setTeamSeed(seed)
        show('team')
        return teamActionReceipt(seed.model)
      }
      case 'session.new':
        newSession()
        return tr('已回到新对话入口，尚未创建会话。')
      case 'session.resume':
        setSearchSeed(textValue('query'))
        show('search')
        return tr('已打开对话搜索。')
      case 'session.carry':
        await carrySummary(textValue('summary'))
        return tr('已用确认的摘要另开对话，尚未发送。')
      case 'session.organize':
        setOrganizeTitle(textValue('title'))
        show('conversationCard')
        return tr('已打开对话整理；保存仍须原有确认。')
      case 'session.usage':
        show('context')
        return tr('已打开上下文与用量。')
      case 'session.copy': {
        const last = [...msg].reverse().find((message) => message.role === 'assistant')
        if (last) copy(last.text)
        else notice(tr('尚无回复。'))
        return last ? tr('已复制最后回复。') : tr('尚无回复。')
      }
      case 'settings':
        setFirstSection('models')
        show('settings')
        return tr('已打开设置。')
      case 'appearance':
        show('appearance')
        return tr('已打开外观设置。')
      case 'maintenance':
        setFirstSection('data')
        show('settings')
        return tr('已打开诊断与更新。')
      case 'help':
        tutorial()
        return tr('已打开互动教程。')
      case 'feedback':
        setFeedbackSeed({
          title: textValue('title'),
          steps: textValue('steps'),
          actual: textValue('actual'),
          expected: textValue('expected'),
          kind: textValue('kind'),
          category: textValue('category'),
        })
        await accessProject('feedback')
        return tr('已打开反馈草稿；公开发布仍须原有确认。')
      default:
        return tr('动作回执已登记；请在工作台完成后续操作。')
    }
  }

  async function handleNativeAction(action: Action, result: ActionResult) {
    if (action.id === 'session.compact') {
      await refresh(paths.session(active?.id || ''), paths.sessions(w))
      notice(tr('已保存确认的摘要。'))
      return
    }
    if (result.sessionId) {
      await refresh(paths.session(result.sessionId), paths.sessions(w))
      if (result.sessionId !== active?.id) {
        if (active)
          void cards
            .save(result.sessionId, { parent: active.id })
            .catch(() => notice(tr('未保存分支关系。'), true))
        openSession(result.sessionId)
      }
      close()
    }
  }

  async function browser() {
    if (demo) {
      show('demo')
      return
    }
    try {
      const r = await api.post<{ code: string }>('/pair-code')
      pair(r.code)
      show('pair')
      await window.misakaDesktop?.openBrowser()
    } catch (e) {
      noticeError(e)
    }
  }
  const stopReply =
    active?.allowedActions.includes('abort') && !active.stopping
      ? () => void command(active, 'abort').catch((e) => notice(err(e), true))
      : undefined
  const steerReply =
    active?.allowedActions.includes('steer') && !active.stopping
      ? (message: string) =>
          void command(active, 'steer', message)
            .then(() => notice(tr('已将插话内容送入当前轮次。')))
            .catch((e) => notice(err(e), true))
      : undefined
  const composer = (
    <>
      {w && caps('goals') && (
        <GoalStatusBar
          w={w}
          goal={activeGoal}
          onOpen={(gid) => {
            setLinkedGoal(gid)
            setGoalCommand('')
            void accessProject('goals')
          }}
          notice={notice}
        />
      )}
      {active && (
        <NextMessage
          key={draftKey}
          slot={'queue:' + w + ':session:' + active.id}
          working={posting}
          stop={stopReply}
          steer={steerReply}
          autoSend={
            setup.configured && !setup.preferences?.localOnly
              ? (queued) => {
                  void command(active, 'input', queued, picked).catch((e) => notice(err(e), true))
                }
              : undefined
          }
          canMove={!text && !awaitingReceipt && !busy && !resume}
          move={(next) => {
            setText(next)
            focusComposer()
          }}
        />
      )}
      {!posting && (
        <>
          <Composer
            key={draftKey}
            commands={
              caps('actions')
                ? {
                    workspace: w,
                    goals: caps('goals'),
                    session: active,
                    docs,
                    runs: deskRuns,
                    projects,
                    setup,
                    ...planOptions,
                    onSelect: chooseAction,
                  }
                : undefined
            }
            history={active?.messages
              .filter(
                (m) =>
                  m.role === 'user' &&
                  !m.sourceIds?.length &&
                  m.mode !== 'extract' &&
                  !credentialInDraft(m.text),
              )
              .map((m) => m.text)
              .slice(-30)}
            text={text}
            setText={setText}
            mode={selectedMode}
            setMode={(next) => {
              if (next === 'extract') configure({ methods: [], members: [], deep: false })
              if (next === 'input')
                configure({
                  members: [],
                  deep: false,
                  methods: coordinatorMethods(selectedMethods),
                })
              setMode(next)
            }}
            docs={selection}
            onRemove={(id) => pick(picked.filter((x) => x !== id))}
            onSend={() => void send()}
            onUpload={addFiles}
            onFilePaste={(files) => void uploadFiles(files)}
            onLibrary={() => show('library')}
            onSettings={settings}
            model={setup.configured ? setup.model : ''}
            busy={busy || uploading}
            readOnly={!!resume || awaitingReceipt || !!(onSession && !active)}
            compact={onSession}
            disabled={!!resume || awaitingReceipt || !!(onSession && !active) || !live}
          />
          {!demo && (
            <div className="writing-tools">
              {selectedMode === 'input' && caps('modelControls') && (
                <QuickControls
                  setup={setup}
                  value={once}
                  onChange={(options) => setTemporary({ key: modelKey, options })}
                />
              )}
              <button disabled={busy || awaitingReceipt || !!resume} onClick={() => show('methods')}>
                <ListFilter />
                {tr('方法与工具')}
              </button>
              {active && (
                <button onClick={() => show('context')}>
                  <SlidersVertical />
                  {tr('上下文与费用')}
                </button>
              )}
              <div className="grow" />
              {text && !awaitingReceipt && !busy && (
                <button
                  onClick={() => {
                    setText('')
                    focusComposer()
                  }}
                  title={tr('清空草稿')}
                  aria-label={tr('清空草稿')}
                >
                  <Trash2 />
                  <span>{tr('清空草稿')}</span>
                </button>
              )}
            </div>
          )}
        </>
      )}
    </>
  )
  const sidebar = () => {
    if (narrow) {
      setNav(!nav)
      return
    }
    collapse(!fold)
    localWrite('sidebar', fold ? 'open' : 'closed')
  }
  const openSearch = () => {
    show('search')
  }
  const appearance = () => show('appearance')
  function branchAction(message: Message, index: number) {
    return (
      active && (
        <button
          className="message-branch"
          aria-label={tr('从第 {index} 条消息另开对话').replace('{index}', String(index + 1))}
          onClick={() => {
            setBranch(message)
            show('branch')
          }}
        >
          <GitBranch />
          {tr('另开对话')}
        </button>
      )
    )
  }
  const layout = inExample || current === 'study' || (onSession && !!(peek || latestSource))
  const comparing = onSession ? !!peek : multi
  function selectLayout(on: boolean) {
    if (!onSession) {
      setMulti(on)
      return
    }
    if (!on) look(undefined)
    else if (!peek && latestSource) read(latestSource.source, latestSource.page)
  }
  const goProject = () => show(!caps('workspaces') ? 'demo' : 'project')
  return (
    <div
      className={'app' + (fold ? ' folded' : '') + (nav ? ' nav-open' : '') + (peek ? ' viewing' : '')}
      onDragOver={(e) => {
        e.preventDefault()
        if (e.dataTransfer.types.includes('Files')) drag(true)
      }}
      onDragLeave={(e) => {
        if (!e.relatedTarget) drag(false)
      }}
      onDrop={(e) => {
        e.preventDefault()
        drag(false)
        void uploadFiles(Array.from(e.dataTransfer.files))
      }}
    >
      <input
        type="file"
        aria-label={tr('导入文件')}
        hidden
        multiple
        accept=".pdf,.txt,.md"
        ref={drawer}
        onChange={(e) => {
          void uploadFiles(Array.from(e.target.files || []))
          e.target.value = ''
        }}
      />
      <AppBar
        project={projectName}
        work={current === 'desk' ? tr('共读与研究') : title || tr('工作台')}
        folded={narrow ? !nav : fold}
        toggle={sidebar}
        back={history.back.length ? () => setView(history.back.at(-1)!, 'back') : undefined}
        forward={history.forward.length ? () => setView(history.forward.at(-1)!, 'forward') : undefined}
      >
        <Menu label={tr('文件')}>
          <button onClick={newSession}>
            <SquarePen />
            {tr('新对话')}
          </button>
          <button onClick={goProject}>
            <FolderPlus />
            {tr('新建项目')}
          </button>
          <button onClick={addFiles}>
            <FilePlus2 />
            {tr('导入材料')}
          </button>
          <button onClick={() => show('library')}>
            <LibraryBig />
            {tr('材料库')}
          </button>
          {msg.length > 0 && (
            <button onClick={exportNote}>
              <Download />
              {tr('导出笔记')}
            </button>
          )}
        </Menu>
        <Menu label={tr('研究')}>
          {caps('goals') && (
            <button onClick={() => show('goals')}>
              <Target />
              {tr('持续目标')}
            </button>
          )}
          {supportsDesk && (
            <button onClick={() => openDesk()}>
              <BookOpen />
              {tr('共读与研究')}
            </button>
          )}
          <button onClick={() => show('studies')}>
            <History />
            {tr('研究历史')}
          </button>
          <button onClick={() => show('inbox')}>
            <Inbox />
            {tr('待处理')} {pending || ''}
          </button>
          <button onClick={() => openExample(0)}>
            <BookOpen />
            {tr('探索示例')}
          </button>
        </Menu>
        <Menu label={tr('视图')}>
          <button onClick={appearance}>
            <Palette />
            {tr('外观与主题')}
          </button>
          <button onClick={sidebar}>
            <SlidersHorizontal />
            {tr('切换侧栏')}
          </button>
          {layout && (
            <button onClick={() => selectLayout(!comparing)}>
              <Workflow />
              {comparing ? tr('专注') : tr('多窗')}
            </button>
          )}
          {!demo && (
            <button onClick={browser}>
              <Globe />
              {tr('在浏览器中打开')}
            </button>
          )}
        </Menu>
        <Menu label={tr('设置')}>
          {caps('market') && <button onClick={() => void market()}>{tr('插件市场')}</button>}
          {caps('drafts') && <button onClick={() => show('manage')}>{tr('项目与待办')}</button>}
          {supportsDesk && <button onClick={tutorial}>{tr('互动教程')}</button>}
          <button onClick={settings}>
            <Cog />
            {tr('模型设置')}
          </button>
          <button onClick={appearance}>
            <Palette />
            {tr('外观与主题')}
          </button>
          <button onClick={() => show('tips')}>
            <HelpCircle />
            {tr('使用指南')}
          </button>
        </Menu>
      </AppBar>
      {nav && <button className="shade" aria-label={tr('收起导航')} onClick={() => setNav(false)} />}
      <nav className="side" aria-label={tr('项目与对话')}>
        <div className="side-head">
          <button className="new" onClick={newSession}>
            <SquarePen />
            {tr('新对话')}
          </button>
          <div className="grow" />
          {caps('projectSearch') && (
            <Tool icon={Compass} label={tr('跨项目搜索')} action={() => show('global')} />
          )}
          <Tool icon={Search} label={tr('搜索 (Ctrl K)')} action={openSearch} />
          <Tool icon={LibraryBig} label={tr('材料库')} action={() => show('library')} />
        </div>
        <div className="navscroll" key={w}>
          <div className="label">
            {tr('项目')}
            <div className="grow" />
            <button onClick={goProject}>
              <FolderPlus />
              {tr('新建项目')}
            </button>
          </div>
          {(projects.length ? projects.filter((p) => !p.archived || p.id === w) : [empty]).map((p) => (
            <button
              key={p.id}
              className="navrow project"
              onClick={() => switchProject(p)}
              aria-current={w === p.id}
            >
              {p.id === w ? <ChevronDown /> : <ChevronRight />}
              <ProjectFolder />
              <span>{p === empty ? projectName : p.name}</span>
            </button>
          ))}
          {caps('goals') && (
            <button
              className="navrow"
              onClick={() => {
                setGoalCommand('')
                void accessProject('goals')
              }}
            >
              <Target />
              {tr('持续目标')}
            </button>
          )}
          {supportsDesk && current !== 'home' && current !== 'desk' && (
            <button className="navrow" onClick={() => openDesk()}>
              <BookOpen />
              {tr('共读与研究')}
            </button>
          )}
          <div className="label">
            {tr('最近')}
            <div className="grow" />
            <Tool label={tr('新建对话')} icon={Plus} action={newSession} />
            <Tool label={tr('全部对话')} icon={Ellipsis} action={openSearch} />
          </div>
          {recentChats.slice(0, 18).map((s) => (
            <button
              className="navrow"
              key={s.id}
              aria-current={s.id === focused.id}
              title={s.title}
              onClick={() => openSession(s.id)}
            >
              <MessageCircle />
              <span>
                {cards.get(s.id).pinned ? tr('置顶 ·') + ' ' : ''}
                {s.title}
              </span>
            </button>
          ))}
          {!recentChats.length && (
            <p className="empty-nav">{tr(sessions.length ? '最近的对话已归档' : '还没有会话')}</p>
          )}
          {!!pending && (
            <button className="navrow pending" onClick={() => show('inbox')}>
              <Inbox />
              {tr('待处理')} <small>{pending}</small>
            </button>
          )}
          {current === 'study' && <div ref={setOutline} />}
          {(deskRuns.length > 0 || studies.length > 0) && current !== 'study' && (
            <>
              <div className="label">{tr('最近研究')}</div>
              {deskRuns.slice(0, 4).map((run) => (
                <button
                  key={run.id}
                  className="navrow"
                  title={run.question}
                  onClick={() => openDesk({ runId: run.id })}
                >
                  <NotebookPen />
                  <span>{run.question}</span>
                  <small>{tr(statuses[run.status])}</small>
                </button>
              ))}
              {studies.slice(0, 4).map((run) => (
                <button key={run.id} className="navrow" title={run.question} onClick={() => openRun(run.id)}>
                  <Workflow />
                  <span>{run.question}</span>
                  <ResearchStatusBadge status={run.status} />
                </button>
              ))}
            </>
          )}
          <details
            className="samples"
            open={
              inExample || (!recentChats.length && !studies.length && !deskRuns.length && current === 'home')
            }
          >
            <summary>
              <ChevronRight />
              {tr('探索示例')}
            </summary>
            {examples.map((ex, i) => {
              const ExampleIcon = examplesIcons[i] || BookOpen
              return (
                <button
                  className="navrow"
                  key={i}
                  aria-current={inExample && sampleIndex === i}
                  onClick={() => openExample(i)}
                >
                  <ExampleIcon />
                  <span>{tr(ex.title)}</span>
                </button>
              )
            })}
          </details>
        </div>
        <div className="navfoot">
          <button onClick={demo ? appearance : settings}>
            <Cog />
            {tr('设置')}
          </button>
          <div className="grow" />
          <button onClick={() => show('studies')}>
            <History />
            {tr('研究历史')}
          </button>
          <Tool icon={HelpCircle} label={tr('使用指南')} action={() => show('tips')} />
        </div>
      </nav>
      <div className="bodyarea">
        <header className="top">
          {current === 'desk' ? (
            <button className="page-title" onClick={() => setView(home)}>
              <ArrowLeft />
              <span>{tr('返回工作台')}</span>
            </button>
          ) : (
            <button className="page-title" onClick={openSearch} title={tr('搜索对话')}>
              <MessageSquareText />
              <span>{title || tr('新对话')}</span>
            </button>
          )}
          <div className="grow" />
          {layout && <LayoutSwitch multi={comparing} set={selectLayout} />}
          {msg.length > 0 && <Tool icon={Download} label={tr('导出笔记')} action={exportNote} />}
          {caps('feedback') && (
            <FeedbackButton
              w={w}
              open={() => {
                fillFeedback('')
                void accessProject('feedback')
              }}
              allowed={!!setup.preferences && !setup.preferences.localOnly && !localTarget}
            />
          )}
          <LanguagePicker />
          <Tool icon={Palette} label={tr('外观与主题')} action={appearance} />
          <Tool icon={Settings2} label={tr('模型设置')} action={settings} />
          <span className="divider" />
          <Menu label={tr('更多')} icon={Ellipsis} align="right">
            {active && (
              <>
                <button onClick={() => show('context')}>
                  <SlidersVertical />
                  {tr('上下文与费用')}
                </button>
                {caps('drafts') && (
                  <button onClick={() => show('conversationCard')}>
                    <GitBranch />
                    {tr('整理对话与分支')}
                  </button>
                )}
                <button onClick={() => changeArchive(active.id)}>
                  {archive.ids.has(active.id) ? <ArchiveRestore /> : <Archive />}
                  {archive.ids.has(active.id) ? tr('恢复此对话') : tr('归档此对话')}
                </button>
              </>
            )}
            <button onClick={openSearch}>
              <Search />
              {tr('搜索与归档')}
            </button>
            <button onClick={() => show('projects')}>
              <FolderOpen />
              {tr('切换项目')}
            </button>
            <small>{tr(demo ? '离线预览' : live ? '本机服务已连接' : '正在重连')}</small>
          </Menu>
        </header>
        <div className="view">
          <main>
            {unresolved && (
              <div className="warning">
                {tr('上次研究启动状态待核对。')}
                <button className="secondary" onClick={() => show('studies')}>
                  {tr('查看研究任务')}
                </button>
                <button
                  className="secondary"
                  onClick={() => {
                    setDraft('research:' + w, '')
                    pendingResearch('')
                  }}
                >
                  {tr('已核对')}
                </button>
              </div>
            )}
            {!live && (
              <div className="warning">
                <CloudOff size={15} />
                {tr('正在重连，请先核对上一条消息。')}
              </div>
            )}
            {(workspaces.error || status.error) && <Alert text={err(workspaces.error || status.error)} />}
            {current === 'home' ? (
              <div className={'home scroll' + (supportsDesk ? ' research-home' : '')}>
                <div className="welcome-card">
                  <MisakaLogo size={60} className="welcome-logo" />
                  <h1>
                    {tr('欢迎使用')} <span>Misaka-Agent</span>
                  </h1>
                  <div className="prompt">
                    <button className="project-picker" onClick={() => show('projects')}>
                      <ProjectFolder />
                      <span>{projectName}</span>
                      <ChevronDown />
                    </button>
                    {composer}
                  </div>
                  {supportsDesk && (
                    <section className="desk-entry" aria-label={tr('研究工作台入口')}>
                      <button
                        className="desk-launch"
                        disabled={busy || uploading}
                        aria-label={tr('共读与研究')}
                        onClick={() =>
                          openDesk(
                            selection.length
                              ? { sourceId: selection[0].id, sourceIds: selection.map((d) => d.id) }
                              : {},
                          )
                        }
                      >
                        <BookOpen />
                        <span>
                          {tr('共读与研究')}
                          <small>
                            {selection.length
                              ? tr('从「{name}」开始阅读').replace('{name}', selection[0].name)
                              : deskRuns.length
                                ? tr('回到项目，查阅批注、进度和稿件')
                                : tr('打开原文，做批注、拟计划，核对引文并改稿')}
                          </small>
                        </span>
                        <ChevronRight />
                      </button>
                      {!setup.configured && caps('setup') && (
                        <button className="text-btn setup-entry" onClick={settings}>
                          <Settings2 />
                          {tr('接入模型')}
                        </button>
                      )}
                    </section>
                  )}
                  {caps('projectLinks') && (
                    <button className="text-btn connect-existing" onClick={() => void accessProject('links')}>
                      <FolderOpen size={15} />
                      {tr('连接已有 CLI 项目')}
                    </button>
                  )}
                  {supportsDesk && (
                    <StartHere
                      w={w}
                      docs={docs}
                      desk={desk.data}
                      open={openDesk}
                      upload={addFiles}
                      tutorial={tutorial}
                      market={caps('market') ? market : undefined}
                      manage={caps('drafts') ? () => show('manage') : undefined}
                    />
                  )}
                  <button className="small-sample" onClick={() => openExample(0)}>
                    <BookOpen />
                    {tr('示例 · {title}').replace('{title}', examples[0].title)}
                    <ChevronRight />
                  </button>
                </div>
              </div>
            ) : current === 'desk' ? (
              !supportsDesk || (w !== focused.id && !workspaces.isFetching) ? (
                <Alert text={tr('当前项目不可用，请返回工作台选择项目。')} />
              ) : desk.error && !desk.data ? (
                <div className="row">
                  <Alert text={err(desk.error)} />
                  <button className="secondary" onClick={() => desk.refetch()}>
                    {tr('重新连接')}
                  </button>
                </div>
              ) : !desk.data || sources.isLoading || !w || w !== focused.id ? (
                <LoaderCircle className="spin" />
              ) : (
                <>
                  {(desk.error || sources.error) && <Alert text={err(desk.error || sources.error)} />}
                  <PrivateCopies w={w} enabled={caps('drafts')}>
                    <ResearchDesk
                      openStudy={openRun}
                      openGoal={
                        caps('goals')
                          ? (id) => {
                              setLinkedGoal(id)
                              setGoalCommand('')
                              show('goals')
                            }
                          : undefined
                      }
                      capabilities={hello.capabilities}
                      settingsPath={settingsPath}
                      key={w + ':' + JSON.stringify(deskLaunch)}
                      w={w}
                      desk={desk.data}
                      docs={docs}
                      setup={setup}
                      read={read}
                      notice={notice}
                      launch={deskLaunch}
                      upload={addFiles}
                      settings={settings}
                    />
                  </PrivateCopies>
                </>
              )
            ) : current === 'study' ? (
              <StudyPage
                outline={outline}
                leaveSidebar={() => setNav(false)}
                multi={multi}
                key={focused.id}
                runId={focused.id}
                w={w}
                read={read}
                notice={notice}
              />
            ) : (
              <>
                <div
                  className={multi ? 'tile-grid scroll' : 'scroll thread'}
                  role={multi ? 'region' : undefined}
                  aria-label={multi ? tr('多窗对照') : undefined}
                  ref={scroll}
                >
                  <article className={multi ? 'tile analysis prose' : 'prose'}>
                    {inExample && (
                      <div className="section-kicker">
                        <Compass size={16} />
                        {tr('示例研究 · 虚构材料')}
                      </div>
                    )}
                    {onSession && sessionQ.error && <Alert text={err(sessionQ.error)} />}
                    {msg.map((m, i) =>
                      m.role === 'user' ? (
                        <div key={i} id={'chat-message-' + i} tabIndex={-1} className="question">
                          <span>
                            <small className="sender">
                              <UserRound />
                              {tr('你')}
                            </small>
                            {m.text}
                          </span>
                          {m.sourceIds?.map((d) => (
                            <button className="file-chip" key={d} onClick={() => read(d, 1)}>
                              <FileText size={14} />
                              {docs.find((x) => x.id === d)?.name || tr('材料')}
                            </button>
                          ))}
                          {branchAction(m, i)}
                        </div>
                      ) : (
                        <div className="answer" id={'chat-message-' + i} tabIndex={-1} key={i}>
                          <div className="signature">
                            <MisakaLogo size={22} />
                            Misaka Agent {m.mode === 'extract' && <small>{tr('本地检索 · 原文摘录')}</small>}
                          </div>
                          <RichText text={m.text} sources={m.sourceIds} onRead={read} />
                          {(m as { contextUsage?: ContextUsage[] }).contextUsage?.map((value, n) => (
                            <UsageLine key={n} value={value} />
                          ))}
                          <button
                            className="icon copy"
                            title={tr('复制内容')}
                            aria-label={tr('复制内容')}
                            onClick={() => copy(m.text)}
                          >
                            <Clipboard />
                          </button>
                          {branchAction(m, i)}
                        </div>
                      ),
                    )}
                    {posting && (
                      <div className="answer">
                        <div className="signature">
                          <MisakaLogo size={22} />
                          Misaka Agent
                          <small>
                            {active?.stopping
                              ? tr('正在停止')
                              : active?.state === 'paused'
                                ? tr('已请求暂停')
                                : asks.some((a) => a.sessionId === active?.id)
                                  ? tr('等你回答')
                                  : active?.preview
                                    ? tr('正在回答…')
                                    : tr('正在处理…')}
                          </small>
                          {active &&
                            ['pause', 'resume']
                              .filter((a) => active.allowedActions.includes(a))
                              .map((a) => (
                                <button
                                  className="secondary"
                                  key={a}
                                  onClick={() => void command(active, a).catch((e) => notice(err(e), true))}
                                >
                                  {a === 'pause' ? <Pause /> : <Play />}
                                  {a === 'pause' ? tr('暂停') : tr('继续')}
                                </button>
                              ))}
                        </div>
                        <RichText text={active?.preview || ''} sources={picked} onRead={read} />
                      </div>
                    )}
                    {active?.error && <Alert text={active.error} />}
                    {asks
                      .filter((a) => a.sessionId === focused.id)
                      .map((a) => (
                        <AskCard
                          key={a.id}
                          item={a}
                          done={() => void refresh(paths.questions(w), paths.session(focused.id))}
                          notice={notice}
                        />
                      ))}
                    {resume && (
                      <div className="ask">
                        {tr('上次请求的结果待核对。')}
                        <button
                          className="secondary"
                          onClick={() => {
                            setDraft('pending:' + focused.id, '')
                            checkTurn('')
                            setResume('')
                          }}
                        >
                          {tr('我已核对')}
                        </button>
                      </div>
                    )}
                  </article>
                  {multi &&
                    inExample &&
                    examples[sampleIndex].docs.map((d, i) => (
                      <article className="tile excerpt" key={d.name}>
                        <div className="tile-head">
                          <FileText />
                          {d.name}
                          <div className="grow" />
                          <span>{tr('第 {page} 页').replace('{page}', String(d.page))}</span>
                        </div>
                        <blockquote>{d.text}</blockquote>
                        <button className="text-btn" onClick={() => read(sample(sampleIndex, i), d.page)}>
                          {tr('查看原文')}
                          <ArrowRight />
                        </button>
                      </article>
                    ))}
                </div>
                {inExample ? (
                  <div className="example-actions">
                    <button className="secondary" onClick={newSession}>
                      {tr('返回工作台')}
                    </button>
                    <button
                      className="primary"
                      onClick={() => openExample((sampleIndex + 1) % examples.length)}
                    >
                      {tr('下一个示例')}
                      <ArrowRight />
                    </button>
                  </div>
                ) : (
                  <div className="composer-bottom">{composer}</div>
                )}
              </>
            )}
          </main>
          {peek && (
            <Reader
              key={peek.source + ':' + peek.page + ':' + (peek.anchor?.start ?? '')}
              id={peek.source}
              start={peek.page}
              anchor={peek.anchor}
              w={w}
              doc={docs.find((d) => d.id === peek.source)}
              close={() => {
                if (peek.back) show('library')
                look(undefined)
              }}
            />
          )}
        </div>
      </div>
      {modal === 'native' && pickedAction && (
        <ActionCard
          key={draftKey}
          action={pickedAction.id}
          w={w}
          docs={selection}
          session={active}
          text={text}
          setup={setup}
          generation={once}
          initialParameters={pickedAction.parameters}
          close={close}
          read={read}
          markdown={exportNote}
          onClient={(action, parameters) => runClientAction(action, parameters)}
          onFork={(entryId) => setPickedAction({ id: 'session.fork', parameters: { entryId } })}
          onNative={handleNativeAction}
          onChanged={async () => {
            await refresh(paths.session(focused.id), paths.sessions(w), paths.actions(w, active?.id || ''))
          }}
          onEnsureWorkspace={ensureWorkspace}
        />
      )}
      {modal === 'team' && w && (
        <TeamBoard
          key={w}
          w={w}
          setup={setup}
          initial={teamSeed?.initial ?? contact.initial}
          member={teamSeed?.member ?? contact.member}
          question={teamSeed?.body ?? text}
          title={teamSeed?.title}
          taskId={teamSeed?.taskId}
          model={teamSeed?.model}
          generationSettings={teamSeed?.generationSettings}
          close={close}
        />
      )}
      {modal === 'global' && (
        <GlobalSearch
          projects={projects}
          initial={searchSeed}
          close={close}
          go={(r) => {
            const project = projects.find((p) => p.id === r.workspace)
            if (!project || busy || uploading) return
            switchProject(project)
            if (r.session) {
              setView({ kind: 'session', id: r.session }, 'reset')
              return
            }
            if (r.source || r.run) {
              setDeskLaunch({
                sourceId: r.source,
                note: r.note,
                page: r.page,
                runId: r.run,
                version: r.version,
              })
              setView({ kind: 'desk', id: r.workspace }, 'reset')
            }
          }}
        />
      )}
      {modal === 'goals' && w && caps('goals') && (
        <GoalPanel
          key={w}
          w={w}
          command={goalCommand}
          initialId={linkedGoal}
          docs={docs}
          setup={setup}
          supportsNative={caps('goalNative')}
          bindRecipients={caps('goalModelBinding')}
          goalCloseout={caps('goalCloseout')}
          blocked={desk.data && !desk.error ? (desk.data.localOnly ?? []) : docs.map((d) => d.id)}
          initialSourceIds={picked}
          close={close}
          openRun={async (id) => {
            const latest = await desk.refetch()
            if (latest.error || !latest.data?.runs.some((r) => r.id === id)) {
              notice(latest.error ? err(latest.error) : tr('找不到关联研究，请刷新目标列表。'), true)
              return
            }
            close()
            void openDesk({ runId: id, fromGoal: true })
          }}
          openStudy={(id) => {
            close()
            openRun(id)
          }}
        />
      )}
      {modal === 'graph' && w && (
        <ResearchGraph
          key={w}
          w={w}
          setup={setup}
          materials={selection}
          question={text}
          initialLimits={graphSeed}
          initialMode={graphSeed?.mode}
          initialOutputLanguage={graphSeed?.outputLanguage}
          close={close}
          open={openRun}
          team={() => {
            setFirstSection('team')
            show('settings')
          }}
        />
      )}
      {modal === 'feedback' && w && (
        <Feedback initial={feedbackText} key={w} w={w} close={close} initialFields={feedbackSeed} />
      )}
      {modal === 'links' && w && (
        <LinkedProject workspaceId={w} close={close} modelReady={setup.configured} onModels={settings} />
      )}
      {modal === 'bundles' && w && (
        <Bundles
          w={w}
          close={close}
          initial={selectedMethods}
          market={() => void market()}
          use={(methods) => {
            configure({ methods, members: [], deep: false })
            setMode('input')
            close()
            focusComposer()
          }}
        />
      )}
      {modal === 'appearance' && <Appearance close={close} />}
      {modal === 'settings' && (
        <SettingsCenter
          modelPresets={caps('modelPresets')}
          chatgptLogin={caps('chatgptLogin')}
          lcm={caps('lcm')}
          online={live && navigator.onLine}
          initialSessionId={lcmSession}
          firstSection={firstSection}
          workspaceId={w}
          projectName={projectName}
          capable={caps('preferences')}
          onMarketplace={(section) => void market(false, undefined, section)}
          onAppearance={appearance}
          onTutorial={tutorial}
          setup={setup}
          close={close}
          notice={notice}
          onConnected={() => {
            if (mode === undefined && current !== 'desk') setMode('input')
          }}
        />
      )}
      {modal === 'manage' && (
        <Projects
          projects={projects}
          w={w}
          close={close}
          notice={notice}
          open={(p, rid) => {
            switchProject(p)
            if (rid) {
              setDeskLaunch({ runId: rid })
              setView({ kind: 'desk', id: p.id }, 'reset')
            }
          }}
        />
      )}
      {modal === 'market' && w && (
        <Marketplace
          connectionsFirst={connectionsFirst}
          initialConnection={connection}
          initialTab={marketTab}
          w={w}
          close={close}
          onImport={async (ids) => {
            await refresh(paths.sources(w), '/workspaces/' + url(w) + '/desk')
            if (!ids.length) return
            if (ids.length > 12) {
              notice(tr('已导入材料，请从材料库选取本次文件。'))
              return
            }
            if (current === 'home' || current === 'session') pick(ids)
            notice(tr('已存入项目材料库。关闭插件市场后可继续阅读。'))
          }}
        />
      )}
      {modal === 'project' && (
        <ProjectDialog
          close={close}
          created={async (p) => {
            await refresh(paths.projects)
            switchProject(p)
            notice(tr('已打开 {name}').replace('{name}', p.name))
          }}
        />
      )}
      {modal === 'library' && (
        <Library
          docs={docs}
          selected={picked}
          toggle={toggle}
          open={read}
          upload={addFiles}
          close={close}
          loading={uploading}
        />
      )}
      {modal === 'projects' && (
        <Dialog title={tr('切换项目')} close={close}>
          <div className="doclist">
            {(projects.length ? projects : [empty]).map((p) => (
              <button key={p.id} className="result" onClick={() => switchProject(p)}>
                <ProjectFolder />
                {p === empty ? projectName : p.name}
                {p.id === w && <Check />}
              </button>
            ))}
          </div>
          <div className="foot">
            <button className="primary" onClick={goProject}>
              <Plus />
              {tr('新建项目')}
            </button>
          </div>
        </Dialog>
      )}
      {modal === 'confirm' && (
        <Dialog title={tr('确认发送给模型')} close={close}>
          <p className="explain">
            {tr('接收模型')}　
            <b>
              {modelLabel(setup, setup.provider + '/' + setup.model)}
              {capability && (
                <small> · {profileText({ ...setup.preferences?.generationSettings, ...once })}</small>
              )}
            </b>
          </p>
          {provider?.baseUrl && (
            <p className="explain">
              {tr('接收网关')}　<bdi>{capability?.endpoint || provider.baseUrl}</bdi>
            </p>
          )}
          {selectedMethods.length > 0 && (
            <p className="explain">
              {tr('使用研究方法')} · {selectedMethods.map((m) => m.title + ' ' + m.version).join(' → ')}
            </p>
          )}
          {summaryCaps && (
            <p className="explain">
              {tr('需要压缩对话时，摘要由 {model} 处理 · {endpoint} · {profile}')
                .replace('{model}', modelLabel(setup, summaryModel))
                .replace('{endpoint}', summaryCaps.endpoint)
                .replace('{profile}', profileText(setup.preferences?.stageGeneration?.summary || {}))}
            </p>
          )}
          <p className="explain">
            {tr('将发送本次问题{history}{materials}。请确认内容适合交给该服务，调用可能产生费用。')
              .replace(
                '{history}',
                active?.messages.some((m) => m.mode !== 'extract') ? tr('、相关对话历史') : '',
              )
              .replace('{materials}', selection.length ? tr('和下列材料的相关摘录') : '')}
          </p>
          {selection.length > 0 && (
            <ul className="explain">
              {selection.map((d) => (
                <li key={d.id}>{d.name}</li>
              ))}
            </ul>
          )}
          {handoffChanged && <Alert text={tr('模型、会话或材料范围已经变化。请取消后重新核对。')} />}
          <div className="foot">
            <button className="secondary" onClick={close}>
              {tr('取消')}
            </button>
            <button
              className="primary"
              disabled={handoffChanged || busy || !live}
              onClick={() => void send(true)}
            >
              {tr('确认发送')}
            </button>
          </div>
        </Dialog>
      )}
      {modal === 'pair' && (
        <Dialog title={tr('连接本机浏览器')} close={close}>
          <p className="explain">
            {tr('在这台电脑上打开 {origin}，输入下方的一次性配对码。请勿分享给他人。').replace(
              '{origin}',
              location.origin,
            )}
          </p>
          <div className="pair">{pairing}</div>
          <div className="foot">
            <button className="secondary" onClick={() => copy(pairing)}>
              {tr('复制配对码')}
            </button>
            <button className="primary" onClick={close}>
              {tr('完成')}
            </button>
          </div>
        </Dialog>
      )}
      {modal === 'search' && (
        <ProjectSearch
          w={w}
          sessions={sessions}
          active={active}
          archive={archive.ids}
          changeArchive={changeArchive}
          openSession={openSession}
          openHome={() => setView(home)}
          studies={studies}
          notes={desk.data?.notes}
          openNote={(n) => openDesk({ sourceId: n.sourceId, page: n.page, note: n.id })}
          deskRuns={deskRuns}
          docs={docs}
          openDesk={(id) => void openDesk({ runId: id })}
          openStudy={openRun}
          openExample={openExample}
          read={read}
          close={close}
          openMessage={(i) => {
            close()
            requestAnimationFrame(() => {
              const el = document.getElementById('chat-message-' + i)
              el?.focus({ preventScroll: true })
              el?.scrollIntoView?.({ block: 'center' })
            })
          }}
        />
      )}
      {modal === 'methods' && (
        <Methods
          close={close}
          append={appendPrompt}
          recent={msg}
          mode={selectedMode}
          canPlan={supportsDesk}
        />
      )}
      {modal === 'thinking' && (
        <GenerationDialog
          setup={setup}
          value={once}
          onChange={(options) => setTemporary({ key: modelKey, options })}
          close={close}
        />
      )}
      {modal === 'skills' && w && (
        <SkillPicker
          w={w}
          initial={selectedMethods}
          close={close}
          onChoose={(method) => {
            if (method.role !== '总管') {
              configure({ methods: [method], members: [method.role] })
              setMode('research')
            } else if (selectedMethods.length >= 4) {
              notice(tr('一次对话最多组合 4 种方法。'), true)
              return
            } else {
              configure({ methods: [...selectedMethods, method] })
              if (selectedMode === 'extract') setMode('input')
            }
            close()
            focusComposer()
          }}
        />
      )}
      {modal === 'conversationCard' && active && (
        <ConversationCard
          key={active.id}
          session={active}
          cards={cards}
          initialTitle={organizeTitle || undefined}
          open={openSession}
          close={close}
          outline={() => {
            setBranch({ role: 'user', text: localOutline(active.messages), sourceIds: [] })
            show('branch')
          }}
        />
      )}
      {modal === 'branch' && branch && (
        <BranchDialog message={branch} docs={docs} close={close} create={createBranch} busy={busy} />
      )}
      {modal === 'context' && active && (
        <ConversationInfo
          close={close}
          session={active}
          selection={selection}
          setup={setup}
          project={projectName}
          mode={selectedMode}
          onLcm={
            caps('lcm')
              ? () => {
                  setLcmSession(active.id)
                  setFirstSection('lcm')
                  show('settings')
                }
              : undefined
          }
        />
      )}
      {modal === 'inbox' && (
        <Dialog title={tr('待处理')} close={close}>
          {!pending && (
            <p className="explain">
              {tr('暂时没有需要你确认的问题或计划。研究暂停并等待你处理时，会在这里提醒。')}
            </p>
          )}
          {asks.map((a) => (
            <button className="result" key={a.id} onClick={() => openSession(a.sessionId)}>
              <MessageCircle />
              {a.questions[0]?.question}
            </button>
          ))}
          {plans.map((a) => (
            <button className="result" key={a.id} onClick={() => openDesk({ runId: a.id })}>
              <NotebookPen />
              {tr(statuses[a.status])} · {a.question}
            </button>
          ))}
          {approvals.map((a) => (
            <button className="result" key={a.id} onClick={() => openRun(a.id)}>
              <Workflow />
              {a.question}
            </button>
          ))}
        </Dialog>
      )}
      {modal === 'studies' && (
        <Dialog title={tr('研究任务')} close={close}>
          {!deskRuns.length && !studies.length && supportsDesk && (
            <p className="explain">
              {tr(
                '选择材料，写下问题，Misaka 将先拟定研究计划。你可以逐步审阅、修改计划，最后导出研究报告。',
              )}
            </p>
          )}
          {studiesQ.error && <Alert text={err(studiesQ.error)} />}
          {!demo && !supportsDesk && (
            <p className="explain">
              {tr('请升级配套服务，设置本次调用上限后再新建研究。目前可查看历史任务。')}
            </p>
          )}
          <div className="doclist">
            {deskRuns.map((s) => (
              <button className="result" key={s.id} onClick={() => openDesk({ runId: s.id })}>
                <NotebookPen />
                <span>{s.question}</span>
                <small>
                  {s.practice ? tr('演示') : s.mode === 'standard' ? tr('精简') : tr('深度')} ·{' '}
                  {tr(statuses[s.status])}
                </small>
              </button>
            ))}
            {studies.map((s) => (
              <button className="result" key={s.id} onClick={() => openRun(s.id)}>
                <Workflow />
                <span>{tr('旧版研究 · {question}').replace('{question}', s.question)}</span>
                <ResearchStatusBadge status={s.status} />
              </button>
            ))}
          </div>
          {(demo || supportsDesk) && (
            <div className="foot">
              <button className="primary" onClick={() => (demo ? show('demo') : openDesk({ question: '' }))}>
                <Plus />
                {tr('新建研究')}
              </button>
            </div>
          )}
        </Dialog>
      )}
      {modal === 'tips' && (
        <Dialog title={tr('使用指南')} close={close}>
          <div className="tips">
            <h3>{tr('1 打开原文')}</h3>
            <p>
              {tr(
                '打开「共读与研究」试读六页示例，或把 PDF、Markdown、TXT 拖进项目。本地检索和批注无需模型。',
              )}
            </p>
            <h3>{tr('2 提出问题')}</h3>
            <p>
              {tr(
                '「方法与工具」提供可修改的提问。对话发送前可核对接收方。新建研究时，先选材料、页码与要交给研究组的内容，再确认计划和调用上限。',
              )}
            </p>
            <h3>{tr('3 核对与改稿')}</h3>
            <p>
              {tr(
                '点引文返回原页。研究稿修改后可选版本、导出 Word。普通对话可用右上角的导出按钮保存 Markdown 笔记。',
              )}
            </p>
            <h3>{tr('4 继续上次的工作')}</h3>
            <p>
              {tr(
                '按 Ctrl / ⌘ + K 找回草稿与归档对话。Alt + ↑ / ↓ 在本对话的问题和当前草稿间切换。Shift + Enter 换行。回答中写的下一条只留在本机，取回后可改写。停止回答只影响本条对话。',
              )}
            </p>
          </div>
          <p className="hint">
            Misaka Desktop {desktopVersion}　·　Agent {hello.agentVersion}　·　
            {tr(demo ? '离线示例' : '本机连接')}
          </p>
          <div className="foot">
            {supportsDesk && (
              <button className="primary" onClick={tutorial}>
                {tr('开始互动教程')}
              </button>
            )}
            <button className="secondary" onClick={() => openExample(0)}>
              {tr('体验史料比对')}
              <ArrowRight />
            </button>
          </div>
        </Dialog>
      )}
      {modal === 'demo' && (
        <Dialog title={tr('离线示例')} close={close}>
          <p className="explain">
            {tr('这个预览可以查阅三份示例、核对出处并导出笔记。要导入自己的文件或使用模型，请打开桌面应用。')}
          </p>
          <div className="foot">
            {location.protocol !== 'file:' && (
              <button className="secondary" onClick={exit}>
                {tr('连接本机服务')}
              </button>
            )}
            <button className="primary" onClick={() => openExample(0)}>
              {tr('查看示例')}
            </button>
          </div>
        </Dialog>
      )}
      {over && <div className="drag">{tr('松开以导入材料')}</div>}
      {(toast || uploading) && (
        <div role="status" className={'toast' + (toast?.bad ? ' bad' : '')}>
          {uploading ? (
            <>
              <LoaderCircle className="spin" />
              {tr('正在读取材料…')}
            </>
          ) : (
            <>
              <span>{toast?.text}</span>
              {toast?.action === 'settings' && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => {
                    say(undefined)
                    settings()
                  }}
                >
                  {tr('打开模型设置')}
                </button>
              )}
              {toast?.action === 'goals' && caps('goals') && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => {
                    say(undefined)
                    show('goals')
                  }}
                >
                  {tr('查看持续目标')}
                </button>
              )}
              {toast?.action === 'library' && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => {
                    say(undefined)
                    show('library')
                  }}
                >
                  {tr('打开材料库')}
                </button>
              )}
              {toast?.action === 'retry' && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => {
                    say(undefined)
                    void refresh(paths.setup, paths.projects)
                  }}
                >
                  {tr('重新连接')}
                </button>
              )}
            </>
          )}
          <button aria-label={tr('关闭提示')} onClick={() => say(undefined)}>
            <X size={15} />
          </button>
        </div>
      )}
    </div>
  )
}

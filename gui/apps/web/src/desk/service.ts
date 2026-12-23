import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, cache, err, id, paths, refresh, saveBlob, ServiceError, url, type Notify } from '../api'
import { tr } from '../locale'

type NoteFields = { sourceId: string; page: number; quote: string; text: string; question: string }
export type PageRange = { first: number; last: number }
export type PrivateNote = NoteFields & {
  required?: Grant[]
  id: string
  version: number
  sourceVersion?: string
  parentId: string | null
  runId: string | null
  runVersion?: number
  start?: number
  end?: number
  firstPage?: number
  lastPage?: number
  ranges?: PageRange[]
}
export type Selection = { noteId: string; noteVersion: number; part: 'question' | 'text'; value: string }
export type ReadingSelection = {
  readingId: string
  revision: number
  nodeId: string
  sectionIndex: number
  value: string
}
export type RunReadingSelection = ReadingSelection & {
  originNumbers?: number[]
}
export const maxReadingSelections = 12
export const maxReadingSelectionChars = 4000
export function readingParagraphs(text: string): string[] {
  return text
    .split(/\n\s*\n/)
    .map((p) => p.trim())
    .filter(Boolean)
}
export function coversRanges(granted: PageRange[], required: PageRange[]): boolean {
  const sorted = [...granted].sort((a, b) => a.first - b.first || a.last - b.last)
  return required.every(({ first, last }) => {
    let next = first
    for (const range of sorted) {
      if (range.first <= next && range.last >= next) next = range.last + 1
    }
    return next > last
  })
}
export function coversMaterials(granted: Grant[], required: Grant[]): boolean {
  return required.every((need) => {
    const match = granted.find((g) => g.sourceId === need.sourceId)
    return !!match && coversRanges(match.ranges, need.ranges)
  })
}
export type Grant = {
  sourceId: string
  ranges: PageRange[]
  name?: string
  number?: number
  sourceVersion?: string
}
type ResolvedGeneration = import('../api').Generation & { endpoint: string; requested: string }
export interface Plan extends PageRange {
  generationSettings?: import('../api').Generation
  rolesGeneration?: Record<string, import('../api').Generation>
  generationResolved?: Record<string, ResolvedGeneration>
  generationByStage?: Record<string, Record<string, ResolvedGeneration>>
  materials?: Grant[]
  allowSupplement?: boolean
  engine?: 'native'
  planApproval?: boolean
  replacesRunId?: string
  replacedBy?: string
  method?: { id: string; version: string; role: string; title?: string } | null
  sourceId: string
  ranges?: PageRange[]
  outputLanguage?: 'zh-CN' | 'en' | 'ja'
  derivedFrom?: string
  planVersion?: number
  question: string
  mode: 'standard' | 'deep'
  practice: boolean
  members: string[]
  memberModels: Record<string, string>
  independent: boolean
  twoReaders?: boolean
  differentModels?: boolean
  topic: string
  model: string
  limit: number
  chosen: Selection[]
  readingSelections?: ReadingSelection[]
}
export const relations = {
  support: '支持',
  contradict: '反驳',
  indirect: '转引',
  same_source: '同源',
  pending: '待核',
}
export type Check = {
  sourceId?: string
  paragraphId: string
  page: number
  quote: string
  start?: number
  relation: keyof typeof relations
  reason: string
}
export type Evidence = Partial<Check> & {
  sourceNumber?: number
  label: string
  page: number
  quote: string
  version: string
  end?: number
  before?: string
  after?: string
  layer?: string
  verified?: boolean
  printedPage?: string | null
  checkedBy?: string
}
export type ManuscriptAction = 'revised' | 'retained' | 'none' | 'pending'
export type Issue = {
  sourceId?: string
  sourceNumber?: number
  question: string
  decision: string
  reason: string
  by?: string
  page?: number
  impact?: string
  check?: string
  quote?: string
  condition?: string
  missingEvidence?: boolean
  checkedBy?: string
  delivered?: boolean
  answered?: boolean
  adopted?: boolean | null
  manuscriptAction?: ManuscriptAction
  manuscriptParagraphIds?: string[]
}
export const pendingIssueDecision = '待核'
export const issueDecisions = [pendingIssueDecision, '修订', '保留', '暂不采纳'] as const
export type IssueCheck = {
  index: number
  decision: (typeof issueDecisions)[number]
  reason: string
}
export type Draft = {
  version: number
  body: string
  review?: string
  checks?: Check[]
  issueChecks?: IssueCheck[]
}
export type Proposal = {
  id: string
  version: number
  paragraphId: string
  by: string
  body: string
  status: 'open' | 'accepted' | 'dismissed'
}
export type Edition = {
  number: number
  body: string
  by: string
  sources?: Evidence[]
  pending?: string[]
  review?: string
  issues?: Issue[]
  issueChecks?: Issue[]
  paragraphs?: { id: string; text: string; pending: string[] }[]
  links?: { noteId: string; noteVersion: number; part: string; page: number; paragraphIds: string[] }[]
}
export type Receipt = {
  toolRequest?: string
  contextUsage?: import('../api').ContextUsage
  pageCoverage?: { sourceNumber: number; page: number; length: number; ranges: [number, number][] }[]
  method?: Plan['method']
  locations?: { sourceId: string; page: number }[]
  selectedLocations?: { sourceId: string; page: number }[]
  directoryLocations?: { sourceId: string; page: number }[]
  id: string
  by: string
  model: string
  kind: string
  pages: number[]
  firstPages?: number[]
  directoryPages?: number[]
  selectedPages?: number[]
  tokens?: number | null
  requestId?: string
  taskId?: string
  nodeId?: string
  sequence?: number
  stageIndex?: number
  invalid?: boolean
  responseModel?: string
  role?: string
  inputChars?: number
  truncated?: boolean
  status: 'reserved' | 'completed' | 'unknown' | 'unsent'
}
export interface DeskRun extends Plan {
  usage?: import('../api').StudyUsage
  workingText?: string
  partial?: boolean
  incompleteFirst?: boolean
  goalId?: string
  extension?: import('./Assignments').Extension
  extensions?: import('./Assignments').Extension[]
  workspaceId?: string
  toolRequest?: import('../ToolBindings').ToolRequest
  toolBindings?: { requires: string[] }
  toolHistory?: { id: string; tool: string; role: string; state: string; index: number }[]
  id: string
  driver?: string
  nativeRunId?: string
  canClose?: boolean
  canResumeOnOpen?: boolean
  sourceVersion?: string
  stages?: {
    kind: string
    by: string
    label: string
    extra?: import('./Assignments').Extension
    readPages?: number[]
  }[]
  receipts?: Receipt[]
  limits?: { max_depth: number; max_nodes: number }
  used: number
  status: 'planned' | 'running' | 'stopped' | 'interrupted' | 'done' | 'limited' | 'revoked'
  phase: string
  error: string
  findings: { by: string; text: string; kind: string }[]
  issues: Issue[]
  inquiries?: {
    id: string
    by: string
    question: string
    page: number
    sourceId?: string
    status: 'queued' | 'sent' | 'answered'
    answer?: string
  }[]
  pending: string[]
  sources: Evidence[]
  versions: Edition[]
  draft?: (Draft & { id?: string }) | null
  archivedDraft?: Draft
  proposals?: Proposal[]
  adopted: number | null
  archived?: { number: number; body: string; by: string }[]
  chosen: (Selection & { sourceId?: string; page: number; noteVersion: number })[]
  readingSelections?: RunReadingSelection[]
}
export interface DeskState {
  revision: number
  localOnly?: string[]
  notes: PrivateNote[]
  runs: DeskRun[]
  sampleId: string | null
}
export function grants(run: DeskRun): Grant[] {
  return run.materials?.length
    ? run.materials
    : [{ sourceId: run.sourceId, ranges: allowed(run), number: 1, sourceVersion: run.sourceVersion }]
}
export const statuses = {
  planned: '待批准',
  running: '研究中',
  stopped: '已停止',
  interrupted: '已中断',
  done: '已交稿',
  limited: '受限交稿',
  revoked: '已撤权',
}
type Command =
  | { action: 'sample' }
  | {
      action: 'proposeExtension'
      runId: string
      by: string
      sourceId: string
      page: number
      question: string
      planVersion: number
    }
  | { action: 'decideExtension'; runId: string; proposalId: string; accept: boolean; planVersion: number }
  | { action: 'declineSupplement'; runId: string }
  | { action: 'privacy'; sourceId: string; localOnly: boolean }
  | ({ action: 'note'; noteId?: string } & NoteFields)
  | ({ action: 'plan' } & Plan)
  | { action: 'approve'; runId: string; planVersion?: number }
  | { action: 'stop' | 'resume' | 'resumeOnOpen' | 'revoke' | 'close'; runId: string }
  | { action: 'ask'; sourceId?: string; runId: string; by: string; question: string; page: number }
  | ({ action: 'revise' | 'draft'; runId: string; draftId?: string } & Draft)
  | { action: 'adopt' | 'reread'; runId: string; version: number }
  | { action: 'discardDraft'; runId: string; version: number; draftId?: string }
  | ({ action: 'propose'; runId: string } & Omit<Proposal, 'id' | 'status'>)
  | { action: 'accept' | 'dismiss'; runId: string; version: number; proposalId: string }

export const deskPath = (w: string) => '/workspaces/' + url(w) + '/desk'
// Keep actionable local service messages. Never display a provider's raw
// error payload, which may contain request headers or account details.
export function deskError(error: unknown) {
  if (error == null) return ''
  const message = typeof error === 'string' ? error : err(error)
  if (!message) return ''
  const code = message.match(/(?:^|HTTP(?:\/\d(?:\.\d)?)?\s+|状态码[\s：:]*)\b([45]\d{2})\b/i)?.[1]
  if (
    !code &&
    message.length <= 400 &&
    /[\u4e00-\u9fff]/.test(message) &&
    !/(?:https?:|authorization|bearer|api[ _-]?key|secret|token|sk-|[a-z0-9_-]{12,}|[\r\n{}])/i.test(message)
  )
    return message
  const status = code ?? (error instanceof ServiceError ? String(error.status) : '')
  const hint =
    status === '401' || status === '403' ? tr('请核对接入设置和授权。') : tr('请核对服务状态和本次用量。')
  return status
    ? tr('请求未完成（HTTP {status}）。{hint}').replace('{status}', status).replace('{hint}', hint)
    : tr('请求未完成。{hint}').replace('{hint}', hint)
}
const newest = (prior: DeskState | undefined, next: DeskState) =>
  prior && prior.revision > next.revision ? prior : next

export function useDeskState(w: string, enabled: boolean) {
  const path = deskPath(w)
  return useQuery<DeskState>({
    queryKey: [path],
    enabled: !!w && enabled,
    staleTime: 0,
    queryFn: async ({ signal }) => {
      const state = await api.get<DeskState>(path, signal)
      return newest(cache.getQueryData<DeskState>([path]), state)
    },
    refetchInterval: ({ state }) => (state.data?.runs.some((r) => r.status === 'running') ? 1000 : false),
  })
}

export type DeskActions = ReturnType<typeof useDeskActions>
export function useDeskActions(w: string, revision: number, notice: Notify) {
  const path = deskPath(w)
  const [busy, setBusy] = useState(false)
  const locked = useRef(false)
  async function once<T>(work: () => Promise<T>): Promise<T | undefined> {
    if (locked.current) return
    locked.current = true
    setBusy(true)
    try {
      return await work()
    } catch (e) {
      if (e instanceof ServiceError && e.status === 409) {
        await refresh(path, paths.sources(w), paths.setup)
        notice(deskError(e) + ' ' + tr('· 请核对刷新后的内容再操作。'), true)
      } else {
        notice(
          deskError(e) +
            (e instanceof ServiceError && e.status < 500 ? '' : ' ' + tr('请刷新核对结果，未自动重发。')),
          true,
        )
      }
    } finally {
      locked.current = false
      setBusy(false)
    }
  }
  function send(command: Command) {
    return once(async () => {
      const next = await api.post<DeskState>(path, { ...command, requestId: id(), revision })
      cache.setQueryData<DeskState>([path], (old) => newest(old, next))
      if (command.action === 'sample') await refresh(paths.sources(w))
      return next
    })
  }
  function exportWord(runId: string, version: number, sourcePack = false) {
    return once(async () => {
      const file = await api.post<{ content: string; filename: string }>(path + '/export', {
        ...(sourcePack ? { sourcePack: true } : {}),
        runId,
        version,
        revision,
      })
      const bytes = Uint8Array.from(atob(file.content), (c) => c.charCodeAt(0))
      saveBlob(
        new Blob([bytes], {
          type: sourcePack
            ? 'application/zip'
            : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        }),
        file.filename,
      )
      return true
    })
  }
  return { busy, send, exportWord }
}

export function scope(first: number, last: number) {
  return first === last
    ? tr('第 {page} 页').replace('{page}', String(first))
    : tr('第 {first}–{last} 页').replace('{first}', String(first)).replace('{last}', String(last))
}
export function allowed(plan: PageRange & { ranges?: PageRange[] }) {
  return plan.ranges?.length ? plan.ranges : [{ first: plan.first, last: plan.last }]
}
export const includesPage = (ranges: PageRange[], page: number) =>
  Number.isInteger(page) && ranges.some(({ first, last }) => first <= page && page <= last)

// A returned manuscript may depend on more pages than the one holding its note.
export function covers(ranges: PageRange[], note: PrivateNote) {
  const required = note.ranges?.length
    ? note.ranges
    : [{ first: note.firstPage ?? note.page, last: note.lastPage ?? note.page }]
  return (
    includesPage(ranges, note.page) &&
    required.every(({ first, last }) => {
      let next = first
      for (const range of ranges) {
        if (range.first <= next && range.last >= next) next = range.last + 1
      }
      return next > last
    })
  )
}
export const pageList = (ranges: PageRange[]) =>
  ranges.map(({ first, last }) => scope(first, last)).join(tr('、'))
export function excerpt(ranges: PageRange[]) {
  const selection: PageRange[] = []
  let count = 4
  for (const { first, last } of ranges) {
    selection.push({ first, last: Math.min(first + count - 1, last) })
    count -= last - first + 1
    if (count <= 0) break
  }
  return pageList(selection)
}

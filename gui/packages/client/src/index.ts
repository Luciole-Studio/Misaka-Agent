import type * as Wire from './generated'
export * from './skills'
export type Hello = Omit<Wire.Hello, 'apiMajors'> & { apiMajors: number[] }
export type ServiceCatalog = Wire.ServiceCatalog
export type ServiceOperation = Wire.OperationSpec
export type McpProviderCapability = Wire.ProviderCapability
export type ServiceCoverage = Wire.CoverageSpec
export type StoreCounts = Wire.StoreCounts
export type StoreScope = Wire.StoreScope
export type StoreItem = Wire.StoreItem
export type StoreCatalog = Wire.StoreCatalog
export type StoreFinding = Wire.StoreFinding
export type StoreInspectResult = Wire.StoreInspectResult
export type McpEnvField = Wire.McpEnvField
export type McpRegistryEntry = Wire.McpRegistryEntry
export type McpRegistryResponse = Wire.McpRegistryResponse
export type StdioMcpSpec = Wire.StdioMcpSpec
export type StdioMcpStatus = Wire.StdioMcpStatus
export type ThemeContrastReport = Wire.ThemeContrastReport
export type ThemeModeAnchors = Wire.ThemeModeAnchors
export type ThemeRecord = Wire.ThemeRecord
export type ThemeCatalogResponse = Wire.ThemeCatalogResponse
export type ThemePreviewResponse = Wire.ThemePreviewResponse
export type ThemeImportResponse = Wire.ThemeImportResponse
export interface Workspace {
  id: string
  name: string
  createdAt: string
}
export interface Material {
  id: string
  sourceVersion?: string
  name: string
  kind: string
  size: number
  pages: number
  needsOcr?: boolean
}
export interface Page {
  name: string
  text: string
  page: number
  pages: number
  printedPage?: string | null
}
export type Message = Wire.Message & { mode?: 'extract' | 'input' }
export type Row = { id: string; workspaceId: string; title: string; updatedAt?: string }
export type Session = Row &
  Omit<Wire.Snapshot, 'messages'> & { messages: Message[]; stopping?: boolean; streamRevision?: number }
export type Receipt = Wire.Receipt & { error?: string; runId?: string }
export interface Provider {
  id: string
  name: string
  models: string[]
  hasCredential: boolean
}
export interface Setup {
  configured: boolean
  provider: string
  model: string
  coordinatorModel: string
  sisters: string[]
  sisterModels?: Record<string, string>
  providers: Provider[]
}
export interface Review {
  kind: 'plan' | 'reconcile' | 'consent'
  nodeId: string
  round: number
  toolCallId: string
  version?: string
  summary: string
  details: string
}
export interface StudyNode {
  id: string
  question: string
  status: string
  kind: string
  parents: string[]
  depth: number
  plans?: Array<{ round: number; text: string }>
  cards: {
    id: string
    title: string
    status: string
    assignee: string | null
    attempts?: { generation: number; attempt: number; status: string; assignee?: string }[]
    kind: string
    attempt: number
    round: number
  }[]
  artifacts: { id: string; title: string; kind: string }[]
}
export interface MemberObjection {
  executedTaskIds?: string[]
  branchNodeIds?: string[]
  planRef?: string
  id: string
  taskId: string
  nodeId: string
  by: string
  claim: string
  evidence: string
  impact: string
  minimalCheck: string
  changeCondition: string
  demonstratedError: boolean
  late: boolean
  answer?: string
  disposition?: string
  correction?: string
  reason?: string
}
export interface DoctorCheck {
  id: string
  label: string
  status: 'ok' | 'warn' | 'fail'
  summary: string
  fix?: string
}
export interface DoctorReport {
  ok: boolean
  online: boolean
  platform: string
  python: string
  version: string
  counts: { ok: number; warn: number; fail: number }
  checks: DoctorCheck[]
}
export interface PrefixAttributionItem {
  kind: string
  section: string
  index: number | null
  preserved: number
  total: number
}
export interface PrefixAttribution {
  total: number
  appendOnly: number
  changed: number
  recent: PrefixAttributionItem[]
}
export interface StudyUsage {
  confirmed: number
  total: number | null
  input: number | null
  output: number | null
  cacheRead: number | null
  reasoning: number | null
  estimatedCostUsd: number | null
  unknown: number
  held: number | null
  inFlight: number
  incomplete: boolean
  prefixAttribution?: PrefixAttribution | null
}
export interface Study {
  needsReview?: boolean
  budget?: { used: number; cap?: number; usage?: StudyUsage }
  waitingReason?: string | null
  limits?: {
    planApproval?: boolean
    mode?: string
    outputLanguage?: string
    maxDepth: number
    maxCalls?: number | null
    maxNodes: number
    parallel: number
    sisterParallel: number
  }
  id: string
  workspaceId: string
  question: string
  status: string
  phase: string
  ownerInstanceId: string
  revision: number
  allowedActions: string[]
  nodes: StudyNode[]
  reviews: Review[]
  questions: string[]
  memberObjections?: MemberObjection[]
  report?: string
  error?: string
  sourceIds: string[]
}
export type Interaction = Wire.Interaction
export class ServiceError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }
}
export function negotiate(hello: Hello) {
  if (!hello.apiMajors?.includes(1)) throw new Error('此版本与本机服务不兼容。请更新 Misaka。')
  return 1
}
const actions = ['input', 'abort', 'pause', 'resume', 'stop', 'approve', 'revise', 'reject', 'extract']
export const can = (hello: Hello, scope: string, allowed: string[], action: string) =>
  hello.capabilities.includes(scope) && allowed.includes(action) && actions.includes(action)
export function mergeSnapshot<
  T extends { id: string; revision: number; ownerInstanceId: string; streamRevision?: number },
>(a: T | undefined, b: T) {
  return a &&
    a.id === b.id &&
    a.ownerInstanceId === b.ownerInstanceId &&
    (a.revision > b.revision ||
      (a.revision === b.revision && (a.streamRevision ?? 0) > (b.streamRevision ?? 0)))
    ? a
    : b
}
export function splitReference(text: string, ids: string[]) {
  const parts: (string | { source: string; page: number })[] = []
  let prev = 0
  for (const m of text.matchAll(/\[(\d{1,3}):(\d{1,6})\]/g)) {
    const source = ids[Number(m[1]) - 1],
      page = Number(m[2])
    if (!source || !page) continue
    if (m.index > prev) parts.push(text.slice(prev, m.index))
    parts.push({ source, page })
    prev = m.index + m[0].length
  }
  if (prev < text.length) parts.push(text.slice(prev))
  return parts
}
type Change = Wire.Change
export function parseEvents(data: string) {
  const blocks = data.split(/\r?\n\r?\n/),
    rest = blocks.pop() ?? '',
    events: Change[] = []
  for (const block of blocks) {
    const json = block
      .split(/\r?\n/)
      .filter((l) => l.startsWith('data:'))
      .map((l) => l.slice(5).trim())
      .join('\n')
    if (json) events.push(JSON.parse(json))
  }
  return { events, rest }
}
export class Api {
  private token = ''
  constructor(private request: typeof fetch = fetch.bind(globalThis)) {}
  async connect(code: string) {
    const { token } = await this.json<{ token: string }>('/api/pair', {
      method: 'POST',
      body: JSON.stringify({ code }),
      headers: { 'Content-Type': 'application/json' },
    })
    return this.resume(token)
  }
  async resume(token: string) {
    this.token = token
    const hello = await this.json<Hello>('/api/hello')
    negotiate(hello)
    return hello
  }
  getCredential() {
    return this.token
  }
  private async do(path: string, opts: RequestInit = {}) {
    const headers = new Headers(opts.headers)
    if (this.token && path !== '/api/pair') headers.set('Authorization', 'Bearer ' + this.token)
    const r = await this.request(path, {
      ...opts,
      headers,
      cache: 'no-store',
      redirect: 'error',
      credentials: 'omit',
    })
    if (!r.ok) {
      const b = await r.json().catch(() => null)
      throw new ServiceError(
        r.status,
        typeof b?.error === 'string' ? b.error : '请求未完成 (' + r.status + ')',
      )
    }
    return r
  }
  private async json<T>(path: string, opts?: RequestInit): Promise<T> {
    return (await this.do(path, opts)).json()
  }
  get<T>(path: string, signal?: AbortSignal) {
    return this.json<T>('/api/v1' + path, { signal })
  }
  post<T>(path: string, data: unknown = {}) {
    return this.json<T>('/api/v1' + path, {
      method: 'POST',
      body: JSON.stringify(data),
      headers: { 'Content-Type': 'application/json' },
    })
  }
  del<T>(path: string, data?: unknown) {
    return this.json<T>('/api/v1' + path, {
      method: 'DELETE',
      ...(data !== undefined
        ? { body: JSON.stringify(data), headers: { 'Content-Type': 'application/json' } }
        : {}),
    })
  }
  file(path: string, file: File) {
    return this.json<Material>('/api/v1' + path + '?name=' + encodeURIComponent(file.name), {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    })
  }
  async blob(path: string, signal?: AbortSignal) {
    return (await this.do('/api/v1' + path, { signal })).blob()
  }
  async watch(id: string, onChange: (event: Change) => void, onOpen: () => void, signal: AbortSignal) {
    const r = await this.do('/api/v1/events?workspaceId=' + encodeURIComponent(id), {
      headers: { Accept: 'text/event-stream' },
      signal,
    })
    if (!r.body) throw new Error('没有收到事件流')
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader()
    let data = ''
    onOpen()
    try {
      while (!signal.aborted) {
        const { done, value } = await reader.read()
        if (done) break
        const { events, rest } = parseEvents(data + value)
        data = rest
        if (data.length > 1024 * 1024) throw new Error('事件流异常')
        events.forEach(onChange)
      }
    } finally {
      await reader.cancel().catch(() => {})
    }
  }
}

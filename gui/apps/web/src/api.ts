export * from '../../../packages/client/src'
import {
  Api,
  mergeSnapshot,
  type Workspace,
  type Setup as ServiceSetup,
  type Session,
  type Row,
  type Study,
  type Material,
  type Interaction,
} from '../../../packages/client/src'
import { QueryClient, useQuery } from '@tanstack/react-query'
import { tr } from './locale'
export type TextAnchor = { start: number; end: number; quote: string }
export type SetupProvider = ServiceSetup['providers'][number] & {
  baseUrl?: string | null
  credentialEnv?: string | null
  envAvailable?: boolean | null
  credentialStorage?: 'system' | 'file' | 'external' | 'none'
  credentialRevision?: string | null
}
export type Generation = { contextWindow?: number | null; maxOutput?: number | null; reasoning?: string }
export type ActionParameterType =
  | 'string'
  | 'integer'
  | 'boolean'
  | 'identifier'
  | 'string[]'
  | 'identifier[]'
  | 'settings'
export type ActionParameterValue = string | number | boolean | string[] | Generation | null
export type ActionParametersValues = Record<string, ActionParameterValue>
export type ActionParameter = {
  name: string
  type: ActionParameterType
  required: boolean
  default: ActionParameterValue
  options: (string | number | boolean)[] | null
  descriptionKey: string
  minLength?: number
  maxLength?: number
  minimum?: number
  maximum?: number
  minItems?: number
  maxItems?: number
}
export type ActionModelPolicy = {
  requiresModel: boolean
  allowedModels: 'none' | 'configured' | 'confirmed-roles' | 'selected' | 'member-role' | string
  allowModelOverride: boolean
  allowReasoningOverride: boolean
  allowContextWindowOverride: boolean
  allowMaxOutputOverride: boolean
  source: 'none' | 'project-preferences' | 'confirmed-plan' | string
}
export type ActionPermission = {
  capabilities: string[]
  workspace: 'required' | string
  materials: 'none' | 'selected' | 'approved-run' | string
  members: 'none' | 'selected' | 'project-roster' | string
  external: boolean
}
export type ActionCost = {
  kind: 'zero' | 'possible' | string
  modelCalls: number | null
  budgetSource: string
  mayIncurProviderFee: boolean
}
export type ActionRecipient = { kind: 'local' | 'member' | 'external' | string; selection: string }
export type ActionExecutionPlan = {
  mode: 'native' | 'client'
  handler: string
  steps: string[]
  sideEffects: string
  delegateRoute: string | null
  guiPath: string | null
}
export type ActionExecution = {
  mode: 'native' | 'client'
  preview: string
  execute: string
  handler: string
  sideEffects: string
  writes: boolean
  eventKind: string | null
  delegateRoute: string | null
}
export type ActionRecovery = {
  duplicateRequest: 'return-original-receipt' | string
  sameIdDifferentContent: 'conflict' | string
  unknownReceipt: 'inspect-before-manual-retry' | string
  staleRevision: 'refresh-and-preview' | string
  confirmation: 'digest-bound' | string
  receiptRoute: string
}
export type Action = {
  id: string
  alias: string
  labels: Record<string, string>
  effect: string
  unavailable?: string | null
  contractVersion: number
  parameters: ActionParameter[]
  modelPolicy: ActionModelPolicy
  permission: ActionPermission
  cost: ActionCost
  recipient: ActionRecipient
  guiPath: string | null
  execution: ActionExecution
  recovery: ActionRecovery
}
export type ActionCatalog = { actions: Action[]; capabilities?: string[] }
export type ActionRequest = {
  requestId: string
  workspaceId: string
  action: string
  sessionId?: string
  ownerInstanceId?: string
  revision?: number
  parameters: ActionParametersValues
  confirmation?: string
}
export type ActionResult = {
  requestId: string
  action?: string
  contractVersion?: number
  parameters?: ActionParametersValues
  title?: string
  calls?: number
  status?: 'accepted' | 'completed' | 'rejected' | 'unknown'
  clientRequired?: boolean
  sessionId?: string
  error?: string
  entries?: { id: string; parent?: string; label: string; local: boolean }[]
  hits?: { sourceId: string; name: string; page: number; start: number; end: number; quote: string }[]
  scanned?: number
  complete?: boolean
  executionPlan?: ActionExecutionPlan
  cost?: ActionCost
  permission?: ActionPermission
  recipient?: ActionRecipient
  guiPath?: string | null
  confirmationDigest?: string
  confirmation?: string
}
export type ModelCapability = {
  supportsMaxOutputTokens?: boolean
  contextWindow: number
  maxOutput: number
  levels: string[]
  endpoint: string
  fingerprint: string
  researchDefault: string
  isLocal?: boolean
}
export type ContextUsage = {
  methods?: { id: string; version: string; digest: string }[]
  breakdown?: Record<string, number>
  purpose?: string
  model?: string
  contextWindow: number
  maxOutput: number
  reasoning: string
  requested: string
  wireReasoning?: string
  wireOutput?: number
  estimatedInput: number
  reportedInput?: number
  reportedOutput?: number
  reportedReasoning?: number
  reportedCacheRead?: number
  reportedCacheWrite?: number
  reportedCacheMiss?: number
  reportedCost?: number | null
}
export interface PreferenceValues {
  generationSettings?: Generation
  rolesGeneration?: Record<string, Generation>
  mode: 'standard' | 'deep'
  limit: number | null
  localOnly: boolean
  allowedLocalModel?: string
  stageModels?: Record<string, string>
  stageGeneration?: Record<string, Generation>
  recommendIndependent: boolean
  model: string
  roles: Record<string, string>
  readingSize: 'compact' | 'regular' | 'large'
  readingFont: 'sans' | 'serif'
  textWidth: 'compact' | 'regular' | 'wide'
  terms: string
  openLast: boolean
  notify: boolean
  warnRemaining: number
  sendKey: 'enter' | 'modified'
}
export type Setup = Omit<ServiceSetup, 'providers'> & {
  providers: SetupProvider[]
  modelCapabilities?: Record<string, ModelCapability>
  preferences?: PreferenceValues
  preferenceScopes?: Record<'app' | 'project', { revision: number; values: Partial<PreferenceValues> }>
  supportsMigration?: boolean
  defaults?: string
}
export function modelLabel(setup: Setup, ref = '') {
  const id = ref.split('/', 1)[0]
  if (!id.startsWith('desktop-')) return ref
  const provider = setup.providers.find((p) => p.id === id)
  return (provider?.name || tr('兼容服务')) + ' / ' + ref.slice(id.length + 1)
}
export const stepProvider = 'step5-air'
export const stepGateway = 'https://co.air-outer.com/v1'
export function stepIssue(provider: SetupProvider | undefined, model: string, enteringKey = false) {
  if (
    !provider ||
    provider.baseUrl !== stepGateway ||
    model !== 'step-5' ||
    provider.credentialEnv !== 'STEP_5_API'
  )
    return tr('Step-5 网关、模型或凭据来源与指定配置不一致。请检查本机服务。')
  if (
    !provider.envAvailable &&
    !enteringKey &&
    !(provider.credentialStorage === 'system' && provider.hasCredential)
  ) {
    if (provider.credentialStorage) return tr('未连接 Step-5，请填写密钥或检查本机系统凭据。')
    return tr('未检测到 STEP_5_API。请在系统环境变量中设置该项，完全退出 Misaka 后重新打开。')
  }
  return ''
}
export const api = new Api()
export const cache = new QueryClient({
  defaultOptions: {
    queries: { refetchOnWindowFocus: true, retry: false, staleTime: 10000, gcTime: 5 * 60 * 1000 },
  },
})
export const url = (s: string) => encodeURIComponent(s)
export const err = (e: unknown) =>
  e instanceof TypeError && /fetch|network/i.test(e.message)
    ? tr('暂时无法连接 Misaka，请检查应用是否仍在运行。')
    : e instanceof Error
      ? e.message
      : tr('操作未完成，请重试。')
export function useGet<T>(path: string, enabled = true, refetchInterval: number | false = false) {
  return useQuery<T>({
    queryKey: [path],
    queryFn: ({ signal }) => api.get<T>(path, signal),
    enabled: !!path && enabled,
    refetchInterval,
  })
}
export const paths = {
  setup: '/setup',
  projects: '/workspaces',
  sources: (w: string) => '/workspaces/' + url(w) + '/materials',
  sessions: (w: string) => '/sessions?workspaceId=' + url(w),
  studies: (w: string) => '/research/runs?workspaceId=' + url(w),
  questions: (w: string) => '/interactions?workspaceId=' + url(w),
  session: (s: string) => '/sessions/' + url(s),
  study: (s: string) => '/research/runs/' + url(s),
  actions: (w: string, s = '') => '/actions?workspaceId=' + url(w) + '&sessionId=' + url(s),
}
export const refresh = (...keys: string[]) =>
  Promise.all(keys.map((k) => cache.invalidateQueries({ queryKey: [k] })))
export type WorkspaceData = { workspaces: Workspace[] }
export type SourceData = { materials: Material[] }
export type SessionsData = { sessions: Row[] }
export type StudiesData = { runs: Study[] }
export const loadSetup = () => useGet<Setup>(paths.setup)
export function useSession(s: string, enabled: boolean) {
  const key = paths.session(s)
  return useQuery<Session>({
    queryKey: [key],
    enabled: !!s && enabled,
    queryFn: async ({ signal }) => {
      const next = await api.get<Session>(key, signal)
      return mergeSnapshot(cache.getQueryData<Session>([key]), next)
    },
  })
}
export const useQuestions = (w: string, enabled: boolean) =>
  useGet<{ interactions: Interaction[] }>(paths.questions(w), !!w && enabled)
export interface Notice {
  kind: 'ok' | 'error'
  text: string
}
export type Notify = (text: string, error?: boolean) => void
export type Mode = 'extract' | 'input' | 'research'
export const id = () => crypto.randomUUID()
export function saveBlob(blob: Blob, name: string) {
  const a = document.createElement('a')
  a.download = name.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '-')
  a.href = URL.createObjectURL(blob)
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 20000)
}
declare global {
  interface Window {
    misakaDesktop?: import('./recovery').StateBridge & {
      updates?(action: string, value?: string): Promise<unknown>
      skin?(dataUrl?: string): Promise<string>
      openAuthorization?(url: string): Promise<void>
      getPairCode(): Promise<string>
      chooseDirectory(): Promise<string | null>
      openBrowser(): Promise<void>
      maintenance?(action: 'directory' | 'backup' | 'restore'): Promise<void>
    }
  }
}

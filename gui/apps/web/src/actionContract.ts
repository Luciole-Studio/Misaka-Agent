import {
  ServiceError,
  type Action,
  type ActionParameter,
  type ActionParametersValues,
  type ActionParameterValue,
  type ActionRequest,
  type Generation,
} from './api'
import { tr } from './locale'

const copy = <T>(value: T): T => (value == null ? value : JSON.parse(JSON.stringify(value)))

export function defaultActionParameters(
  parameters: ActionParameter[],
  seed: ActionParametersValues = {},
): ActionParametersValues {
  const values: ActionParametersValues = {}
  for (const parameter of parameters) {
    values[parameter.name] =
      Object.prototype.hasOwnProperty.call(seed, parameter.name) && seed[parameter.name] !== undefined
        ? copy(seed[parameter.name])
        : copy(parameter.default)
  }
  return values
}

const empty = (value: ActionParameterValue | undefined) =>
  value == null || value === '' || (Array.isArray(value) && value.length === 0)

export function validateActionParameters(action: Action, values: ActionParametersValues): string {
  const declared = new Set(action.parameters.map((parameter) => parameter.name))
  for (const name of Object.keys(values)) {
    if (!declared.has(name)) return tr('此动作不接受参数：{name}').replace('{name}', name)
  }
  for (const parameter of action.parameters) {
    const name = parameter.name
    const value = values[name]
    if (parameter.required && (empty(value) || (typeof value === 'string' && !value.trim())))
      return tr('缺少必填参数：{name}').replace('{name}', name)
    if (value == null) continue
    if (parameter.type === 'string' || parameter.type === 'identifier') {
      if (typeof value !== 'string') return tr('参数类型无效：{name}').replace('{name}', name)
      const minimum = parameter.minLength ?? (parameter.type === 'identifier' ? 1 : 0)
      const maximum = parameter.maxLength ?? (parameter.type === 'identifier' ? 256 : Infinity)
      if (value.length < minimum || value.length > maximum)
        return minimum === maximum
          ? tr('{name} 长度必须为 {count}。').replace('{name}', name).replace('{count}', String(maximum))
          : tr('{name} 长度必须在 {min}–{max} 之间。')
              .replace('{name}', name)
              .replace('{min}', String(minimum))
              .replace('{max}', String(maximum))
    } else if (parameter.type === 'integer') {
      if (typeof value !== 'number' || !Number.isInteger(value))
        return tr('参数必须为整数：{name}').replace('{name}', name)
      if (parameter.minimum != null && value < parameter.minimum)
        return tr('参数值过小：{name}').replace('{name}', name)
      if (parameter.maximum != null && value > parameter.maximum)
        return tr('参数值过大：{name}').replace('{name}', name)
    } else if (parameter.type === 'boolean') {
      if (typeof value !== 'boolean') return tr('参数必须为布尔值：{name}').replace('{name}', name)
    } else if (parameter.type === 'string[]' || parameter.type === 'identifier[]') {
      if (!Array.isArray(value) || value.some((item) => typeof item !== 'string'))
        return tr('参数必须为文字列表：{name}').replace('{name}', name)
      if (parameter.minItems != null && value.length < parameter.minItems)
        return tr('参数项目过少：{name}').replace('{name}', name)
      if (parameter.maxItems != null && value.length > parameter.maxItems)
        return tr('参数项目过多：{name}').replace('{name}', name)
      if (parameter.type === 'identifier[]' && value.some((item) => !item || item.length > 256))
        return tr('列表包含无效编号：{name}').replace('{name}', name)
    } else if (parameter.type === 'settings') {
      if (typeof value !== 'object' || Array.isArray(value))
        return tr('参数必须为设置对象：{name}').replace('{name}', name)
      const settings = value as Generation
      for (const key of ['contextWindow', 'maxOutput'] as const) {
        const limit = settings[key]
        if (limit != null && (typeof limit !== 'number' || !Number.isInteger(limit)))
          return tr('模型参数必须为整数：{name}.{key}').replace('{name}', name).replace('{key}', key)
      }
      if (settings.reasoning != null && typeof settings.reasoning !== 'string')
        return tr('推理参数必须为文字：{name}').replace('{name}', name)
    }
    if (parameter.options && !parameter.options.includes(value as string | number | boolean))
      return tr('参数取值无效：{name}').replace('{name}', name)
  }
  for (const name of ['sourceIds', 'lenses', 'using']) {
    const value = values[name]
    if (Array.isArray(value) && value.length !== new Set(value).size)
      return tr('参数重复：{name}').replace('{name}', name)
  }
  if (action.id === 'chat' && Boolean(values.expectedProvider) !== Boolean(values.expectedModel))
    return tr('服务商和模型必须成对确认。')
  return ''
}

export function actionRequest(
  action: Action,
  workspaceId: string,
  parameters: ActionParametersValues,
  requestId: string,
  session?: { id: string; ownerInstanceId: string; revision: number },
): ActionRequest {
  return {
    requestId,
    workspaceId,
    action: action.id,
    ...(session
      ? { sessionId: session.id, ownerInstanceId: session.ownerInstanceId, revision: session.revision }
      : {}),
    parameters,
  }
}

export type TeamActionSeed = {
  initial: 'task' | 'sister'
  member?: string
  title?: string
  body?: string
  taskId?: string
  model?: string
  generationSettings?: Generation
}

export type ResearchGraphActionSeed = {
  maxDepth: number
  maxNodes: number
  parallel: number
  sisterParallel: number
  maxCalls: number
  mode: 'standard' | 'deep'
  outputLanguage?: 'zh-CN' | 'en' | 'ja'
}

export type ReadingActionSeed = {
  readAction?: string
  question: string
  sourceId?: string
  sourceIds: string[]
  readingLimit: number
  readingModel?: string
  readingId?: string
  readingNodeId?: string
  readingFocus?: string
  readingLenses: string[]
  readingUsing: string[]
}

const parameterText = (parameters: ActionParametersValues, name: string) =>
  typeof parameters[name] === 'string' ? (parameters[name] as string) : ''

const parameterIds = (parameters: ActionParametersValues, name: string) =>
  Array.isArray(parameters[name])
    ? (parameters[name] as string[]).filter((item) => typeof item === 'string')
    : []

const parameterInteger = (parameters: ActionParametersValues, name: string, fallback: number) =>
  typeof parameters[name] === 'number' ? (parameters[name] as number) : fallback

export function teamActionSeed(action: Action, parameters: ActionParametersValues): TeamActionSeed {
  const settings = parameters.generationSettings
  return {
    initial: action.id === 'team' ? 'task' : action.id === 'sister' ? 'sister' : 'task',
    member: parameterText(parameters, 'member') || undefined,
    title: parameterText(parameters, 'title') || undefined,
    body: parameterText(parameters, 'body') || parameterText(parameters, 'text') || undefined,
    taskId: parameterText(parameters, 'taskId') || undefined,
    model: parameterText(parameters, 'model') || undefined,
    generationSettings:
      settings != null &&
      typeof settings === 'object' &&
      !Array.isArray(settings) &&
      Object.keys(settings).length
        ? (settings as Generation)
        : undefined,
  }
}

export function researchGraphActionSeed(
  parameters: ActionParametersValues,
  fallbackLimit: number,
): ResearchGraphActionSeed {
  const language = parameterText(parameters, 'outputLanguage')
  return {
    maxDepth: parameterInteger(parameters, 'maxDepth', 1),
    maxNodes: parameterInteger(parameters, 'maxNodes', 6),
    parallel: parameterInteger(parameters, 'parallel', 1),
    sisterParallel: parameterInteger(parameters, 'sisterParallel', 2),
    maxCalls: parameterInteger(parameters, 'maxCalls', fallbackLimit),
    mode: parameters.mode === 'standard' ? 'standard' : 'deep',
    outputLanguage: language === 'zh-CN' || language === 'en' || language === 'ja' ? language : undefined,
  }
}

export function readingActionSeed(action: Action, parameters: ActionParametersValues): ReadingActionSeed {
  const sourceIds = parameterIds(parameters, 'sourceIds')
  return {
    readAction: action.id === 'read' ? 'overview' : action.id.slice(5),
    question: parameterText(parameters, 'question') || parameterText(parameters, 'text'),
    sourceId: sourceIds[0],
    sourceIds,
    readingLimit: parameterInteger(parameters, 'limit', 12),
    readingModel: parameterText(parameters, 'model') || undefined,
    readingId: parameterText(parameters, 'readingId') || undefined,
    readingNodeId: parameterText(parameters, 'nodeId') || undefined,
    readingFocus: parameterText(parameters, 'focus') || undefined,
    readingLenses: parameterIds(parameters, 'lenses'),
    readingUsing: parameterIds(parameters, 'using'),
  }
}

export function teamActionReceipt(model?: string) {
  return model
    ? tr('已打开成员与协作；本次模型 {model}，任务创建和投递仍须原有确认。').replace('{model}', model)
    : tr('已打开成员与协作；模型与推理沿用项目成员偏好，任务创建和投递仍须原有确认。')
}

export function researchGraphReceipt(mode: 'standard' | 'deep', outputLanguage?: string) {
  return tr('已打开多分支研究；{mode}模式{language}。')
    .replace('{mode}', mode === 'standard' ? tr('标准') : tr('深度'))
    .replace(
      '{language}',
      outputLanguage
        ? tr('，输出语言 {language}').replace('{language}', outputLanguage)
        : tr('，输出语言沿用原语义'),
    )
}

export type ActionFailure = { kind: 'conflict' | 'stale' | 'unknown' | 'error'; message: string }
export function actionFailure(error: unknown): ActionFailure {
  if (error instanceof TypeError) {
    return { kind: 'unknown', message: tr('提交结果待核对，系统不会自动重发。') }
  }
  const message = error instanceof Error ? error.message : tr('操作未完成，请重试。')
  if (/请求编号已用于其他操作|同号异内容/.test(message))
    return {
      kind: 'conflict',
      message: tr('请求编号已用于其他内容。请修改后重新预览，未自动重发。'),
    }
  if (/会话已变更|请刷新|重新预览|确认当前操作|其他窗口|正在写入/.test(message))
    return {
      kind: 'stale',
      message: tr('会话、 revision 或确认已变化。请刷新后重新预览，未自动重发。'),
    }
  if (error instanceof ServiceError && error.status >= 500)
    return {
      kind: 'unknown',
      message: tr('服务未确认本次操作。请先核对回执，系统不会自动重发。'),
    }
  return { kind: 'error', message }
}

export function sameActionRequest(a: ActionRequest, b: ActionRequest) {
  return JSON.stringify(a) === JSON.stringify(b)
}

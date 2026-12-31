import { tr } from './locale'
import { useState } from 'react'
import { api, err, type Setup, type Generation, type ModelCapability, type ContextUsage } from './api'
import { Dialog } from './Panels'
import './generation.css'

const names: Record<string, string> = {
  auto: '自动',
  off: '推理关闭',
  minimal: '最小',
  low: '低',
  medium: '中',
  high: '高',
  xhigh: '极高',
  max: '最高',
}
const reasoningText = (level?: string) => tr(names[level || 'auto'] || '自动')
export function generationStages() {
  return {
    select: tr('独立选材'),
    cold: tr('独立初读'),
    evidence: tr('分工取证'),
    counter: tr('反证核查'),
    draft: tr('起草'),
    review: tr('复核'),
    final: tr('定稿'),
    summary: tr('对话压缩摘要'),
  }
}
export function profileText(config: Generation) {
  return tr('窗口 {window} · 输出 {output} · 推理 {reasoning}')
    .replace('{window}', config.contextWindow?.toLocaleString() ?? tr('自动'))
    .replace('{output}', config.maxOutput?.toLocaleString() ?? tr('自动'))
    .replace('{reasoning}', reasoningText(config.reasoning))
}

export function generationIssue(caps: ModelCapability | undefined, config: Generation) {
  if (!caps) return tr('未取得模型能力，请刷新设置。')
  if (caps.supportsMaxOutputTokens === false && config.maxOutput != null)
    return tr('该订阅不支持严格输出上限，请先清空原值。')
  if (config.reasoning && config.reasoning !== 'auto' && !caps.levels.includes(config.reasoning))
    return tr('该模型不支持已选的推理强度，请重新选择。')
  const window = config.contextWindow ?? caps.contextWindow
  if (window > caps.contextWindow || window < 1024 || !Number.isInteger(window))
    return tr('请在 1,024 和模型声明的上限之间选择窗口。')
  if (
    config.maxOutput != null &&
    (!Number.isInteger(config.maxOutput) ||
      config.maxOutput < 1 ||
      config.maxOutput > caps.maxOutput ||
      config.maxOutput >= window)
  )
    return tr('最大输出应低于窗口并符合模型上限。')
  return ''
}

type Props = {
  caps?: ModelCapability
  inherited?: Generation
  value?: Generation
  onChange: (v: Generation) => void
  label?: string
}

export function GenerationFields({ caps, inherited, value = {}, onChange, label = '' }: Props) {
  const spec = { ...inherited, ...value }
  const reserveOnly = caps?.supportsMaxOutputTokens === false
  const outputLabel = reserveOnly ? tr('输出预留') : tr('最大输出')
  const issue = generationIssue(caps, spec)
  return (
    <div className="model-limits">
      <div className="model-grid">
        <label>
          {tr('上下文窗口')}
          <input
            type="text"
            inputMode="numeric"
            aria-label={label + tr('上下文窗口')}
            placeholder={tr('自动 · {limit}').replace(
              '{limit}',
              caps?.contextWindow.toLocaleString() ?? tr('未知'),
            )}
            value={spec.contextWindow ?? ''}
            onChange={(e) => {
              if (/^\d*$/.test(e.target.value))
                onChange({ ...value, contextWindow: e.target.value ? +e.target.value : null })
            }}
          />
        </label>
        <label>
          {outputLabel}
          <input
            type="text"
            inputMode="numeric"
            aria-label={label + outputLabel}
            disabled={reserveOnly && spec.maxOutput == null}
            placeholder={
              reserveOnly
                ? tr('自动预留')
                : tr('自动 · 上限 {limit}').replace('{limit}', caps?.maxOutput.toLocaleString() ?? tr('未知'))
            }
            value={spec.maxOutput ?? ''}
            onChange={(e) => {
              if (/^\d*$/.test(e.target.value))
                onChange({ ...value, maxOutput: e.target.value ? +e.target.value : null })
            }}
          />
        </label>
        <label>
          {tr('推理强度')}
          <select
            aria-label={label + tr('推理强度')}
            value={spec.reasoning ?? 'auto'}
            onChange={(e) => onChange({ ...value, reasoning: e.target.value })}
          >
            <option value="auto">{tr('自动')}</option>
            {spec.reasoning && spec.reasoning !== 'auto' && !caps?.levels.includes(spec.reasoning) && (
              <option value={spec.reasoning} disabled>
                {tr('{level} · 不支持').replace('{level}', reasoningText(spec.reasoning))}
              </option>
            )}
            {caps?.levels.map((level) => (
              <option key={level} value={level}>
                {reasoningText(level)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {caps && (
        <div className="window-presets" role="group" aria-label={label + tr('窗口预设')}>
          <button
            type="button"
            aria-pressed={spec.contextWindow == null}
            onClick={() => onChange({ ...value, contextWindow: null })}
          >
            {tr('自动窗口')}
          </button>
          {[8, 16, 32, 64, 128, 256]
            .filter((size) => size * 1024 <= caps.contextWindow)
            .map((size) => (
              <button
                type="button"
                aria-pressed={spec.contextWindow === size * 1024}
                key={size}
                onClick={() => onChange({ ...value, contextWindow: size * 1024 })}
              >
                {size}K
              </button>
            ))}
        </div>
      )}
      {caps && (
        <p className="hint">
          {reserveOnly
            ? tr('ChatGPT 订阅只预留上下文空间，服务端不支持强制限制输出。需清空已有上限才能发送。')
            : tr('模型上限')}{' '}
          {tr(
            '窗口 {window} · {output} {limit} token。留空自动分配。窗口含输入、工具与预留输出，实际送入可能更少。',
          )
            .replace('{window}', caps.contextWindow.toLocaleString())
            .replace('{output}', outputLabel)
            .replace('{limit}', caps.maxOutput.toLocaleString())}
        </p>
      )}
      {caps && caps.levels.length === 1 && caps.levels[0] === 'off' && (
        <p className="hint">{tr('该模型未声明可调推理档位。')}</p>
      )}
      {issue && <p role="alert">{issue}</p>}
      {Object.keys(value).length > 0 && (
        <button type="button" className="text-btn" onClick={() => onChange({})}>
          {tr('恢复继承值')}
        </button>
      )}
    </div>
  )
}

export function GenerationDialog({
  setup,
  value,
  onChange,
  close,
  inline = false,
}: {
  setup: Setup
  value: Generation
  onChange: (v: Generation) => void
  close: () => void
  inline?: boolean
}) {
  const [draft, edit] = useState(value)
  const caps = setup.modelCapabilities?.[setup.provider + '/' + setup.model]
  const base = setup.preferences?.generationSettings
  const content = !caps ? (
    <p role="alert">{tr('未取得模型能力，请刷新设置。')}</p>
  ) : (
    <>
      <p>
        {setup.model} · {caps.endpoint}
      </p>
      <p className="hint">{tr('只用于这次对话发送及其后续请求，下一次输入恢复默认。')}</p>
      <GenerationFields caps={caps} value={draft} inherited={base} onChange={edit} />
      <div className="foot">
        <button className="secondary" onClick={close}>
          {tr('取消')}
        </button>
        <button
          className="primary"
          disabled={!!generationIssue(caps, { ...base, ...draft })}
          onClick={() => {
            onChange(draft)
            close()
          }}
        >
          {tr('用于本次')}
        </button>
      </div>
    </>
  )
  return inline ? (
    <div className="drawer-stack">{content}</div>
  ) : (
    <Dialog title={tr('本次模型参数')} close={close}>
      {content}
    </Dialog>
  )
}

export function QuickControls({
  setup,
  value,
  onChange,
}: {
  setup: Setup
  value: Generation
  onChange: (v: Generation) => void
}) {
  const [shown, show] = useState(false)
  const caps = setup.modelCapabilities?.[setup.provider + '/' + setup.model]
  const base = setup.preferences?.generationSettings
  if (!caps) return null
  return (
    <>
      <button type="button" title={profileText({ ...base, ...value })} onClick={() => show(true)}>
        {tr('本次参数')}
        {Object.keys(value).length > 0 ? ' ' + tr('· 已调整') : ''}
      </button>
      {shown && (
        <GenerationDialog setup={setup} value={value} onChange={onChange} close={() => show(false)} />
      )}
    </>
  )
}

export function UsageLine({ value: r }: { value: ContextUsage }) {
  return (
    <details className="model-usage">
      <summary>
        {r.purpose === 'summary' ? tr('摘要 ·') + ' ' : ''}
        {r.model ? r.model + ' · ' : ''}
        {tr('窗口 {window} · 估算输入 {input} · {output} {limit}')
          .replace('{window}', r.contextWindow?.toLocaleString() ?? tr('未知'))
          .replace('{input}', r.estimatedInput?.toLocaleString() ?? tr('未知'))
          .replace('{output}', r.wireOutput == null ? tr('输出预留') : tr('最大输出'))
          .replace('{limit}', String(r.maxOutput ?? tr('未知')))}
      </summary>
      <p>
        {r.methods?.map((m) => (
          <span key={m.id}>
            {tr('研究方法')} · {m.id} · {m.version} · {m.digest.slice(0, 10)}
            <br />
          </span>
        ))}
        {r.breakdown && (
          <>
            {tr('估算构成 系统 {system} · 工具 {tools} · 前文 {history} · 本轮消息 {latest} token')
              .replace('{system}', String(r.breakdown.system))
              .replace('{tools}', String(r.breakdown.tools))
              .replace('{history}', String(r.breakdown.history))
              .replace('{latest}', String(r.breakdown.latest))}
            <br />
          </>
        )}
        {tr('所选推理 {requested} · 适配器 {reasoning} · 请求字段 {field} · 请求输出上限 {output}')
          .replace('{requested}', reasoningText(r.requested))
          .replace('{reasoning}', reasoningText(r.reasoning))
          .replace('{field}', r.wireReasoning ?? tr('未明确'))
          .replace('{output}', r.wireOutput == null ? tr('未报告') : String(r.wireOutput))}
      </p>
      <p>
        {tr('服务方回执 输入 {input} · 缓存读取 {cache} · 输出 {output}（其中推理 {reasoning}）')
          .replace('{input}', r.reportedInput == null ? tr('未知') : String(r.reportedInput))
          .replace('{cache}', r.reportedCacheRead == null ? tr('未知') : String(r.reportedCacheRead))
          .replace('{output}', r.reportedOutput == null ? tr('未知') : String(r.reportedOutput))
          .replace('{reasoning}', r.reportedReasoning == null ? tr('未知') : String(r.reportedReasoning))}
      </p>
    </details>
  )
}

export function CompatibleService({
  setup,
  reload,
  select,
}: {
  setup: Setup
  reload: () => Promise<void>
  select: (id: string) => void
}) {
  const [form, edit] = useState({
    name: '',
    baseUrl: '',
    model: '',
    contextWindow: 32768,
    maxOutput: 4096,
    supportsEffort: false,
    localWithoutKey: false,
  })
  const [busy, wait] = useState(false)
  const [status, show] = useState('')
  const local = /^http[s]?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/]|$)/i.test(form.baseUrl)
  async function change(provider?: string) {
    if (busy) return
    if (provider && !window.confirm(tr('从可选服务中移除这项配置？依赖它的项目与计划需要重新选择模型。')))
      return
    wait(true)
    try {
      const result = await api.post<{ provider?: string }>(
        '/setup/compatible',
        provider ? { action: 'remove', provider } : { action: 'register', destination: form },
      )
      await reload()
      if (result.provider) select(result.provider)
      show(provider ? tr('已移除配置。') : tr('已添加配置。请核对接收地址，在模型与服务中验证后保存。'))
    } catch (e) {
      show(err(e))
    } finally {
      wait(false)
    }
  }
  return (
    <details className="model-limits">
      <summary>{tr('添加或管理 OpenAI 兼容服务')}</summary>
      <p className="hint">
        {tr('在本机登记服务。更换地址或型号请另建配置，原密钥不会转移。仅限 HTTPS 或本机地址。')}
      </p>
      <label>
        {tr('服务名称')}
        <input value={form.name} onChange={(e) => edit({ ...form, name: e.target.value })} />
      </label>
      <label>
        {tr('接收地址')}
        <input
          placeholder="https://…/v1"
          value={form.baseUrl}
          onChange={(e) => edit({ ...form, baseUrl: e.target.value, localWithoutKey: false })}
        />
      </label>
      <label>
        {tr('模型标识')}
        <input value={form.model} onChange={(e) => edit({ ...form, model: e.target.value })} />
      </label>
      <div className="model-grid">
        <label>
          {tr('模型窗口上限')}
          <input
            type="number"
            min={1024}
            value={form.contextWindow}
            onChange={(e) => edit({ ...form, contextWindow: +e.target.value })}
          />
        </label>
        <label>
          {tr('输出上限')}
          <input
            type="number"
            min={1}
            value={form.maxOutput}
            onChange={(e) => edit({ ...form, maxOutput: +e.target.value })}
          />
        </label>
      </div>
      <label>
        <input
          type="checkbox"
          checked={form.supportsEffort}
          onChange={(e) => edit({ ...form, supportsEffort: e.target.checked })}
        />{' '}
        {tr('服务支持 reasoning_effort 的低、中、高三档')}
      </label>
      {local && (
        <label>
          <input
            type="checkbox"
            checked={form.localWithoutKey}
            onChange={(e) => edit({ ...form, localWithoutKey: e.target.checked })}
          />{' '}
          {tr('本机服务无需密钥')}
        </label>
      )}
      <button
        type="button"
        className="secondary"
        disabled={
          busy || !form.name.trim() || !form.baseUrl || !form.model || form.contextWindow <= form.maxOutput
        }
        onClick={() => void change()}
      >
        {tr('添加服务')}
      </button>
      {setup.providers
        .filter((p) => /^desktop-[0-9a-f]{24}$/.test(p.id))
        .map((p) => (
          <p key={p.id}>
            {p.name} · {p.models[0]} · {setup.modelCapabilities?.[p.id + '/' + p.models[0]]?.endpoint}
            <button type="button" className="text-btn" disabled={busy} onClick={() => void change(p.id)}>
              {tr('移除服务')}
            </button>
          </p>
        ))}
      {status && <p role="status">{status}</p>}
    </details>
  )
}

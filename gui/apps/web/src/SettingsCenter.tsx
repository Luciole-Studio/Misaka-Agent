import { ModelPresets } from './ModelPresets'
import { ChatGPTLogin } from './ChatGPTLogin'
import { DesktopUpdates } from './DesktopUpdates'
import { Appearance } from './Appearance'
import { LanguagePicker } from './LanguagePicker'
import { tr, useLocale } from './locale'
import { useEffect, useMemo, useState, type ComponentProps, type ReactNode } from 'react'
import {
  Boxes,
  FolderOpen,
  Gauge,
  HardDrive,
  KeyRound,
  Search,
  Settings2,
  ShieldCheck,
} from 'lucide-react'
import { api, cache, err, modelLabel, paths, url, useGet, type PreferenceValues, type Setup } from './api'
import { credentialInDraft } from './recovery'
import { Alert, Dialog, ModelPane, Settings } from './Panels'
import { deskPath, type DeskRun } from './desk/service'
import { CompatibleService, GenerationFields, generationStages } from './GenerationControls'
import { HistoryImport } from './HistoryImport'
import { LcmCenter } from './LcmCenter'
import './settings.css'

export type SettingsSection = 'general' | 'models' | 'privacy' | 'context' | 'connections' | 'maintenance'

type Props = ComponentProps<typeof Settings> & {
  modelPresets?: boolean
  chatgptLogin?: boolean
  lcm?: boolean
  themeExtension?: boolean
  online?: boolean
  initialSessionId?: string
  firstSection?: 'models' | 'team' | 'data' | 'lcm' | 'appearance' | SettingsSection
  workspaceId: string
  projectName: string
  capable: boolean
  canMarket?: boolean
  onMarketplace: (section?: 'skills' | 'connections') => void
  onAppearance: () => void
  onTutorial: () => void
  onLinks?: () => void
}
type Section = (typeof categories)[number][0]
type Scope = 'app' | 'project'
type Overrides = Partial<PreferenceValues>
const categories = [
  [
    '通用与外观',
    Settings2,
    '常规 启动 继续 恢复 通知 帮助 教程 语言 关闭 外观 主题 颜色 键盘 发送 快捷键 阅读器 字体 排版 字号 草稿 自动保存 Word',
  ],
  [
    '模型与团队',
    KeyRound,
    '模型 服务商 密钥 账户 地址 登录 API Step-5 配置 切换 验证 连接 上下文窗口 最大输出 推理强度 兼容服务 成员 协作 总管 角色 Sister 添加 专长 摘要 独立初读 复核',
  ],
  [
    '研究与隐私',
    ShieldCheck,
    '研究 偏好 精简 深度 复核 独立 初读 本机 材料 资料 授权 外发 批注 OCR 私注 指定本机模型 隐私',
  ],
  [
    '上下文与用量',
    Gauge,
    'LCM 维护 备份 恢复 用量 预算 费用 成本 限额 上限 调用 提醒 余额 token trace 缓存 推理 检索 引用 压缩 上下文 术语 召回 历史 记忆',
  ],
  ['连接与集成', Boxes, '插件 市场 方法 安装 Zotero Web MCP 多账户 提供者 连接 技能'],
  ['数据与维护', HardDrive, '目录 版本 诊断 修复 备份 恢复 升级 迁移 会话 导入 历史 CLI 项目'],
] as const

export function workspaceSetup(w: string, capable: boolean) {
  return capable ? paths.setup + (w ? '?workspaceId=' + url(w) : '?scope=desktop') : paths.setup
}

export function useWorkspacePreferences(value?: PreferenceValues) {
  const language = useLocale()
  useEffect(() => {
    if (!value?.notify) return
    const original = document.title
    const last = new Map<string, string>()
    const clear = () => {
      if (document.title.endsWith(' · ' + original)) document.title = original
    }
    // Never include private titles, questions or filenames in a background window.
    const off = cache.getQueryCache().subscribe((event) => {
      if (event.type !== 'updated' || event.action.type !== 'success') return
      const path = event.query.queryKey[0]
      if (typeof path !== 'string' || !path.endsWith('/desk')) return
      const state = event.query.state.data as { runs?: DeskRun[] } | undefined
      for (const run of state?.runs ?? []) {
        if (run.practice) continue
        const key = path + '/' + run.id
        const alert =
          run.status === 'interrupted'
            ? tr('研究中断')
            : run.status === 'limited'
              ? tr('有稿件待核')
              : run.status === 'done'
                ? tr('研究已完成')
                : run.status === 'running' && run.limit - run.used <= value.warnRemaining
                  ? tr('研究额度将用尽')
                  : ''
        if (!document.hasFocus() && alert && last.has(key) && last.get(key) !== alert)
          document.title = alert + ' · ' + original
        last.set(key, alert)
      }
    })
    window.addEventListener('focus', clear)
    return () => {
      off()
      window.removeEventListener('focus', clear)
      clear()
    }
  }, [value?.notify, value?.warnRemaining, language])
  useEffect(() => {
    const root = document.documentElement.dataset
    root.readingSize = value?.readingSize ?? 'regular'
    root.readingFont = value?.readingFont ?? 'serif'
    root.textWidth = value?.textWidth ?? 'regular'
    root.sendKey = value?.sendKey ?? 'enter'
    return () => {
      delete root.readingSize
      delete root.readingFont
      delete root.textWidth
      delete root.sendKey
    }
  }, [value])
}

function Usage({ wid }: { wid: string }) {
  const { data, error } = useGet<{ runs: DeskRun[] }>(deskPath(wid), !!wid)
  const runs = (data?.runs ?? []).filter((run) => !run.practice)
  const receipts = runs.flatMap((run) => run.receipts ?? []).filter((r) => r.status !== 'unsent')
  const confirmed = receipts.filter((r) => r.tokens != null)
  const total = confirmed.reduce((sum, r) => sum + (r.tokens ?? 0), 0)
  return (
    <div className="prefs-info">
      <strong>{tr('本项目 · 可见的研究记录')}</strong>
      {error ? (
        <Alert text={err(error)} />
      ) : data ? (
        <>
          <p>
            {tr('{runs} 项研究 · {receipts} 次调用记录')
              .replace('{runs}', String(runs.length))
              .replace('{receipts}', String(receipts.length))}
          </p>
          <p>
            {confirmed.length
              ? tr('已报告 {count} tokens').replace('{count}', total.toLocaleString())
              : tr('暂无已报告用量')}{' '}
            · {tr('{count} 次用量未知').replace('{count}', String(receipts.length - confirmed.length))}
          </p>
          <p>{tr('不含本机演示、普通对话及旧工作流。费用以服务方账单为准。')}</p>
        </>
      ) : (
        <p>{tr('正在核对用量…')}</p>
      )}
    </div>
  )
}

export function formatDoctorSummary(
  report: import('./api').DoctorReport,
  meta: { desktop: boolean; availableProviders: number; modelReady: boolean },
): string {
  const lines = [
    `### Misaka Diagnostics Summary (v${report.version || 'unknown'})`,
    `- Environment: ${meta.desktop ? 'Desktop' : 'Web'} (${report.platform || 'unknown'}, Python ${report.python || 'unknown'}) | Providers: ${meta.availableProviders} | Model ready: ${meta.modelReady ? 'yes' : 'no'}`,
    `- Checks: ${report.counts.ok} ok, ${report.counts.warn} warn, ${report.counts.fail} fail`,
    '',
  ]
  for (const c of report.checks) {
    const tag = c.status === 'ok' ? 'OK' : c.status === 'warn' ? 'WARN' : 'FAIL'
    const fix = c.fix ? ` (Hint: ${c.fix})` : ''
    lines.push(`- [${tag}] ${c.id} (${c.label}): ${c.summary}${fix}`)
  }
  return lines.join('\n')
}

function DataTools({ setup, reload }: { setup: Setup; reload: () => Promise<void> }) {
  const [result, show] = useState('')
  const [doctorBusy, setDoctorBusy] = useState(false)
  const [doctorReport, setDoctorReport] = useState<import('./api').DoctorReport | null>(null)
  async function runDoctorCheck() {
    setDoctorBusy(true)
    try {
      const report = await api.get<import('./api').DoctorReport>('/diagnostics/doctor')
      setDoctorReport(report)
      show(
        tr('环境自检完成：{ok} 项正常，{warn} 项提醒，{fail} 项异常')
          .replace('{ok}', String(report.counts.ok))
          .replace('{warn}', String(report.counts.warn))
          .replace('{fail}', String(report.counts.fail)),
      )
    } catch {
      show(tr('暂时无法执行环境自检，请确认本机服务运行中。'))
    } finally {
      setDoctorBusy(false)
    }
  }
  const desktop = window.misakaDesktop
  const diagnostic = JSON.stringify(
    {
      connection: 'paired',
      apiMajor: 1,
      availableProviders: setup.providers.length,
      modelReady: setup.configured,
      desktop: !!desktop,
      globalRevision: setup.preferenceScopes?.app.revision,
      projectRevision: setup.preferenceScopes?.project.revision,
    },
    null,
    2,
  )
  return (
    <>
      <p className="explain">
        {tr('当前连接{service}，接口 v1。独立启动的浏览器版与桌面安装版可使用不同的数据目录。').replace(
          '{service}',
          desktop ? tr('桌面端内置服务') : tr('本机服务'),
        )}
      </p>
      {desktop?.maintenance && (
        <div className="prefs-actions">
          <button
            className="secondary"
            onClick={() =>
              void desktop.maintenance?.('directory').catch(() => show(tr('无法打开数据目录。')))
            }
          >
            <FolderOpen />
            {tr('本机数据目录')}
          </button>
          <button
            className="secondary"
            onClick={() =>
              void desktop.maintenance?.('backup').catch(() => show(tr('暂时无法备份，请先保存工作。')))
            }
          >
            {tr('创建备份')}
          </button>
          <button
            className="secondary"
            onClick={() =>
              void desktop.maintenance?.('restore').catch(() => show(tr('暂时无法恢复，请检查备份。')))
            }
          >
            {tr('恢复备份')}
          </button>
        </div>
      )}
      <p className="hint">
        {tr('桌面备份包含内置项目、本机偏好和私注。外部项目目录中的原件需另外备份。系统凭据与本机账户关联。')}
      </p>
      <h4>{tr('本机诊断')}</h4>
      <pre>{diagnostic}</pre>
      <div className="prefs-actions">
        <button
          className="secondary"
          onClick={() =>
            void reload().then(
              () => show(tr('本机服务已响应。')),
              () => show(tr('无法连接服务，请重开工作台。')),
            )
          }
        >
          {tr('核对服务')}
        </button>
        <button
          className="secondary"
          disabled={doctorBusy}
          onClick={() => void runDoctorCheck()}
        >
          {doctorBusy ? tr('正在自检…') : tr('一键环境自检')}
        </button>
        <button
          className="text-btn"
          onClick={() =>
            void navigator.clipboard.writeText(diagnostic).then(
              () => show(tr('已复制上方诊断信息。')),
              () => show(tr('请手动选择上方诊断信息。')),
            )
          }
        >
          {tr('复制诊断')}
        </button>
        {doctorReport && (
          <button
            className="text-btn"
            onClick={() => {
              const summary = formatDoctorSummary(doctorReport, {
                desktop: !!desktop,
                availableProviders: setup.providers.length,
                modelReady: setup.configured,
              })
              if (!navigator.clipboard?.writeText) {
                show(tr('暂时无法复制，请手动选择上方结果。'))
                return
              }
              void navigator.clipboard.writeText(summary).then(
                () => show(tr('已复制环境自检摘要。')),
                () => show(tr('暂时无法复制，请手动选择上方结果。')),
              )
            }}
          >
            {tr('复制自检摘要')}
          </button>
        )}
      </div>
      {doctorReport && (
        <ul className="hint" aria-label={tr('一键环境自检')}>
          {doctorReport.checks.map((c) => (
            <li key={c.id}>
              <strong>
                [{c.status === 'ok' ? '✓' : c.status === 'warn' ? '!' : '✗'}] {c.label}
              </strong>
              ：{c.summary}
              {c.fix ? ` · ${tr('建议：')}${c.fix}` : ''}
            </li>
          ))}
        </ul>
      )}
      <p role="status" className="hint">
        {result}
      </p>
    </>
  )
}

function AddMember({ reload }: { reload: () => Promise<void> }) {
  const [value, set] = useState('')
  const [busy, wait] = useState(false)
  const [status, message] = useState('')
  async function add() {
    wait(true)
    try {
      await api.post('/setup/sister', { specialty: value.trim() })
      await reload()
      set('')
      message(tr('已创建常驻协作者，默认跟随当前模型。'))
    } catch (e) {
      message(err(e))
    } finally {
      wait(false)
    }
  }
  return (
    <details>
      <summary>{tr('添加常驻协作者')}</summary>
      <label>
        {tr('研究专长')}
        <input
          maxLength={256}
          placeholder={tr('如史料考证与年代校勘')}
          value={value}
          onChange={(e) => set(e.target.value)}
        />
      </label>
      <button
        className="secondary"
        disabled={busy || !value.trim() || credentialInDraft(value)}
        onClick={() => void add()}
      >
        {tr('添加成员')}
      </button>
      <p role="status" className="hint">
        {status}
      </p>
    </details>
  )
}

export function SettingsCenter(props: Props) {
  return props.capable ? <Center {...props} /> : <Settings {...props} />
}

function Center({
  modelPresets,
  chatgptLogin,
  lcm,
  themeExtension,
  online,
  initialSessionId,
  firstSection,
  setup,
  close,
  notice,
  onConnected,
  workspaceId: w,
  projectName,
  canMarket = true,
  onMarketplace,
  onAppearance,
  onTutorial,
  onLinks,
}: Props) {
  const path = workspaceSetup(w, true)
  const global = useGet<Setup>(paths.setup, true)
  const [newProvider, chooseProvider] = useState('')
  const language = useLocale()
  const initialSection: Section =
    firstSection === 'general' || firstSection === 'appearance'
      ? categories[0][0]
      : firstSection === 'privacy'
        ? categories[2][0]
        : firstSection === 'context' || firstSection === 'lcm'
          ? categories[3][0]
          : firstSection === 'connections'
            ? categories[4][0]
            : firstSection === 'data' || firstSection === 'maintenance'
              ? categories[5][0]
              : categories[1][0]
  const [section, select] = useState<Section>(initialSection)
  const [modelTab, setModelTab] = useState<'provider' | 'team'>(firstSection === 'team' ? 'team' : 'provider')
  const [showAppearance, setShowAppearance] = useState(firstSection === 'appearance')
  const [query, search] = useState('')
  const visible = categories.filter(([title, , words]) =>
    query
      .trim()
      .toLowerCase()
      .split(/\s+/)
      .every((part) => (tr(title).toLowerCase() + ' ' + title + ' ' + words).toLowerCase().includes(part)),
  )
  const current = visible.find(([name]) => name === section)?.[0] ?? visible[0]?.[0]
  const [scope, choose] = useState<Scope>('app')
  const [draft, edit] = useState<{ values: Overrides; revision: number }>()
  const [busy, wait] = useState(false)
  const [problem, warn] = useState('')
  const scopes = setup.preferenceScopes
  const effective = setup.preferences
  const values = draft?.values ?? scopes?.[scope].values ?? {}
  const models = useMemo(
    () => setup.providers.filter((p) => p.hasCredential).flatMap((p) => p.models.map((m) => p.id + '/' + m)),
    [setup.providers],
  )
  const inherited = scope === 'project' ? scopes?.app.values : {}
  const canSwitch = () => !busy && (!draft || window.confirm(tr('此范围的修改尚未保存，放弃这些修改？')))
  function change(fields: Overrides) {
    if (!scopes) return
    warn('')
    edit({ revision: draft?.revision ?? scopes[scope].revision, values: { ...values, ...fields } })
  }
  function reset(key: keyof PreferenceValues) {
    change({ [key]: undefined })
  }
  function source(key: keyof PreferenceValues) {
    return (
      <span className="prefs-origin">
        {values[key] !== undefined ? (
          <>
            {tr(scope === 'app' ? '应用设置' : '项目设置')}
            <button className="text-btn" onClick={() => reset(key)}>
              {tr('恢复继承')}
            </button>
          </>
        ) : inherited?.[key] !== undefined ? (
          tr('继承应用设置')
        ) : (
          tr('系统默认')
        )}
      </span>
    )
  }
  function field(key: keyof PreferenceValues, title: string, input: ReactNode, detail?: string) {
    return (
      <div className="prefs-field">
        <div className="prefs-label">
          <b>{tr(title)}</b>
          {source(key)}
        </div>
        {input}
        {detail && <p className="hint">{tr(detail)}</p>}
      </div>
    )
  }
  function toggle(
    key: 'openLast' | 'notify' | 'localOnly' | 'recommendIndependent',
    title: string,
    base: boolean,
    detail: string,
  ) {
    const locked = key === 'localOnly' && !!inherited?.localOnly
    return field(
      key,
      title,
      <label className="prefs-checkbox">
        <input
          aria-label={tr(title)}
          type="checkbox"
          checked={locked || (values[key] ?? inherited?.[key] ?? base)}
          disabled={locked}
          onChange={(e) => change({ [key]: e.target.checked })}
        />
        {locked ? tr('由应用限制，项目不能放宽') : tr(detail)}
      </label>,
    )
  }
  function choice<K extends 'mode' | 'readingSize' | 'readingFont' | 'textWidth' | 'sendKey'>(
    key: K,
    title: string,
    base: PreferenceValues[K],
    options: [PreferenceValues[K], string][],
  ) {
    return field(
      key,
      title,
      <select
        aria-label={tr(title)}
        value={values[key] ?? inherited?.[key] ?? base}
        onChange={(e) => change({ [key]: e.target.value })}
      >
        {options.map(([v, name]) => (
          <option key={v} value={v}>
            {tr(name)}
          </option>
        ))}
      </select>,
    )
  }
  function modelChoice(title: string, value: string, fallback: string, update: (value: string) => void) {
    return (
      <label>
        {tr(title)}
        <select aria-label={tr(title)} value={value} onChange={(e) => update(e.target.value)}>
          <option value="">{tr('跟随默认 · {model}').replace('{model}', fallback)}</option>
          {value && !models.includes(value) && (
            <option value={value} disabled>
              {value} · {tr('未连接')}
            </option>
          )}
          {models.map((m) => (
            <option key={m} value={m}>
              {modelLabel(setup, m)}
            </option>
          ))}
        </select>
      </label>
    )
  }
  async function reload() {
    await Promise.all([path, paths.setup].map((key) => cache.invalidateQueries({ queryKey: [key] })))
  }
  async function save() {
    if (!draft || busy) return
    if (credentialInDraft(draft.values.terms ?? '')) {
      warn(tr('术语中可能包含密钥，请移除。'))
      return
    }
    wait(true)
    try {
      const updated = await api.post<Setup>('/setup/preferences', {
        workspaceId: w || undefined,
        scope,
        ...draft,
      })
      if (!updated.preferenceScopes || updated.preferenceScopes[scope].revision !== draft.revision + 1)
        throw Error(tr('设置已经变化，请重新检查。'))
      cache.setQueryData([path], updated)
      edit(undefined)
      warn('')
      notice(scope === 'project' ? tr('已保存项目设置') : tr('已保存应用设置'))
      await cache.invalidateQueries({
        predicate: (q) => typeof q.queryKey[0] === 'string' && q.queryKey[0].startsWith('/setup?'),
      })
    } catch (e) {
      warn(err(e))
    } finally {
      wait(false)
    }
  }
  function pane() {
    if (!scopes || !effective)
      return (
        <button className="secondary" onClick={() => void reload()}>
          {tr('重新加载设置')}
        </button>
      )
    switch (current) {
      case '通用与外观':
        return (
          <>
            {toggle('openLast', tr('继续上次工作'), true, tr('启动后回到最近的工作位置。查看不会启动研究。'))}
            {toggle(
              'notify',
              tr('任务提醒'),
              true,
              tr('窗口失去焦点时，在标题中提醒低额度、待核或中断的研究。'),
            )}
            <div className="prefs-actions">
              <button
                type="button"
                className="secondary"
                aria-expanded={showAppearance}
                onClick={() => {
                  setShowAppearance((v) => !v)
                  onAppearance()
                }}
              >
                {tr('主题与界面字号')}
              </button>
              <LanguagePicker />
              <button type="button" className="secondary" onClick={() => canSwitch() && onTutorial()}>
                {tr('打开互动教程')}
              </button>
            </div>
            {showAppearance && (
              <Appearance
                inline
                themeExtension={themeExtension}
                close={() => setShowAppearance(false)}
                onChange={() => onAppearance()}
              />
            )}
            {choice('sendKey', tr('对话发送键'), 'enter', [
              ['enter', tr('Enter 发送')],
              ['modified', tr('Ctrl / ⌘ + Enter 发送')],
            ])}
            <p className="hint">{tr('Shift + Enter 换行 · Ctrl / ⌘ + K 搜索 · Esc 关闭窗口')}</p>
            {choice('readingSize', tr('原文字号'), 'regular', [
              ['compact', tr('紧凑')],
              ['regular', tr('标准')],
              ['large', tr('大字')],
            ])}
            {choice('readingFont', tr('原文字体'), 'serif', [
              ['serif', tr('宋体 / 衬线')],
              ['sans', tr('与界面一致')],
            ])}
            {choice('textWidth', tr('正文行宽'), 'regular', [
              ['compact', tr('窄')],
              ['regular', tr('标准')],
              ['wide', tr('宽')],
            ])}
            <p className="hint">
              {tr('桌面端有任务时，关窗可选择留在后台、停止并退出或返回。')}
            </p>
          </>
        )
      case '模型与团队': {
        const ref = scope === 'app' ? setup.defaults : values.model || setup.defaults
        const caps = setup.modelCapabilities
        return (
          <>
            <div className="prefs-scope" role="tablist" aria-label={tr('模型与团队')} style={{ marginBottom: 12 }}>
              <button
                type="button"
                role="tab"
                aria-selected={modelTab === 'provider'}
                onClick={() => setModelTab('provider')}
              >
                {tr('模型与服务')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={modelTab === 'team'}
                onClick={() => setModelTab('team')}
              >
                {tr('成员与协作')}
              </button>
            </div>
            {modelTab === 'provider' ? (
              <>
                {chatgptLogin && scope === 'app' && <ChatGPTLogin workspaceId={w} onChange={reload} />}
                {scope === 'app' ? (
                  <ModelPane
                    registeredProvider={newProvider}
                    secure
                    setup={global.data ?? setup}
                    notice={notice}
                    onConnected={onConnected}
                    close={() => {
                      if (!draft) close()
                    }}
                    onRefresh={reload}
                  />
                ) : (
                  <>
                    <p className="explain">
                      {tr('当前生效')}　{modelLabel(setup, setup.provider + '/' + setup.model)}
                    </p>
                    {modelChoice(tr('本项目默认模型'), values.model || '', setup.defaults || '', (v) =>
                      change({ model: v || undefined }),
                    )}
                    {source('model')}
                    <p className="hint">
                      {tr('只显示已接入的模型。设置应用密钥时请切回“应用”。已有计划更换模型后需重新批准。')}
                    </p>
                    <p className="explain">
                      {tr('研究总管')}　{modelLabel(setup, setup.coordinatorModel)}
                    </p>
                  </>
                )}
                {caps &&
                  ref &&
                  field(
                    'generationSettings',
                    tr('模型生成参数') + ' · ' + modelLabel(setup, ref),
                    <GenerationFields
                      caps={caps[ref]}
                      value={values.generationSettings}
                      inherited={inherited?.generationSettings}
                      onChange={(generationSettings) => change({ generationSettings })}
                    />,
                    tr('先保存默认模型，再调整对应参数。修改后已生成的研究计划须重新核对。'),
                  )}
                {caps && scope === 'app' && (
                  <CompatibleService setup={global.data ?? setup} reload={reload} select={chooseProvider} />
                )}
              </>
            ) : (
              <>
                <p className="hint">
                  {tr('以下为研究分工模型。临时分工在每份研究计划中选择。独立初读与复核要求仍需逐次确认。')}
                </p>
                {modelPresets && window.misakaDesktop && (
                  <ModelPresets
                    setup={setup}
                    workspaceId={scope === 'project' ? w : ''}
                    apply={(roles) => change({ roles: { ...values.roles, ...roles } })}
                  />
                )}
                {['last_order', ...setup.sisters].map((id) => (
                  <div key={id}>
                    {modelChoice(
                      id === 'last_order' ? tr('总管') : tr('协作者') + ' ' + id,
                      values.roles?.[id] ?? '',
                      inherited?.roles?.[id] || setup.defaults || '',
                      (model) => {
                        const next = { ...values.roles }
                        if (model) next[id] = model
                        else delete next[id]
                        change({ roles: next })
                      },
                    )}
                    <p className="hint">
                      {tr('当前生效')}　{id === 'last_order' ? setup.coordinatorModel : setup.sisterModels?.[id]}
                    </p>
                    {setup.modelCapabilities && (
                      <details className="model-limits">
                        <summary>
                          {id === 'last_order' ? tr('总管') : id} {tr('· 调整模型参数')}
                        </summary>
                        <GenerationFields
                          label={id + ' '}
                          caps={
                            setup.modelCapabilities[
                              values.roles?.[id] ||
                                inherited?.roles?.[id] ||
                                (id === 'last_order' ? setup.coordinatorModel : setup.sisterModels?.[id]) ||
                                ''
                            ]
                          }
                          value={values.rolesGeneration?.[id]}
                          inherited={{
                            ...inherited?.generationSettings,
                            ...values.generationSettings,
                            ...inherited?.rolesGeneration?.[id],
                          }}
                          onChange={(setting) => {
                            const roles = { ...values.rolesGeneration }
                            if (Object.keys(setting).length) roles[id] = setting
                            else delete roles[id]
                            change({ rolesGeneration: roles })
                          }}
                        />
                      </details>
                    )}
                  </div>
                ))}
                {source('roles')}
                {setup.modelCapabilities &&
                  Object.entries(generationStages()).map(([stage, label]) => {
                    const base = inherited?.stageModels?.[stage]
                    const target =
                      values.stageModels?.[stage] ||
                      base ||
                      (scope === 'project' ? values.model : '') ||
                      setup.defaults ||
                      ''
                    return (
                      <div key={stage} className="prefs-field">
                        {['cold', 'review', 'summary'].includes(stage) &&
                          modelChoice(
                            label + ' · ' + tr('模型'),
                            values.stageModels?.[stage] ?? '',
                            base || (stage === 'summary' ? tr('当前对话模型') : tr('对应成员')),
                            (model) => {
                              const list = { ...values.stageModels }
                              if (model) list[stage] = model
                              else delete list[stage]
                              change({ stageModels: list })
                            },
                          )}
                        <details className="model-limits">
                          <summary>
                            {label} {tr('· 上下文与推理')}
                          </summary>
                          <GenerationFields
                            label={label + ' '}
                            caps={setup.modelCapabilities?.[target]}
                            inherited={inherited?.stageGeneration?.[stage]}
                            value={values.stageGeneration?.[stage]}
                            onChange={(spec) => {
                              const list = { ...values.stageGeneration }
                              if (Object.keys(spec).length) list[stage] = spec
                              else delete list[stage]
                              change({ stageGeneration: list })
                            }}
                          />
                        </details>
                        {stage === 'summary' && (
                          <p className="hint">
                            {tr(
                              '对话触发上下文压缩时，摘要模型可收到历史消息和曾授权的材料。摘要单独设定窗口与推理强度。',
                            )}
                          </p>
                        )}
                      </div>
                    )
                  })}
                <AddMember reload={reload} />
              </>
            )}
          </>
        )
      }
      case '研究与隐私':
        return (
          <>
            {choice('mode', tr('新研究默认方式'), 'standard', [
              ['standard', tr('精简 · 总管可独立完成')],
              ['deep', tr('深度 · 多人取证与复核')],
            ])}
            {toggle(
              'recommendIndependent',
              tr('独立初读建议'),
              true,
              tr('深度研究面向全文且首批选材不完整时，使用已有席位推荐独立初读者。'),
            )}
            {toggle(
              'localOnly',
              tr('仅在本机阅读'),
              false,
              tr('禁止此范围内新的模型对话和正式研究，仍可阅读、检索、写私注和练习。'),
            )}
            {setup.modelCapabilities &&
              field(
                'allowedLocalModel',
                tr('允许指定本机模型处理'),
                <select
                  aria-label={tr('允许指定本机模型处理')}
                  disabled={!!(values.localOnly || inherited?.localOnly || inherited?.allowedLocalModel)}
                  value={values.allowedLocalModel || inherited?.allowedLocalModel || ''}
                  onChange={(e) => change({ allowedLocalModel: e.target.value })}
                >
                  <option value="">{tr('不限定模型 · 仍须授权材料')}</option>
                  {models
                    .filter((ref) => setup.modelCapabilities?.[ref]?.isLocal)
                    .map((ref) => (
                      <option key={ref} value={ref}>
                        {setup.providers.find((p) => ref.startsWith(p.id + '/'))?.name} ·{' '}
                        {ref.slice(ref.indexOf('/') + 1)} · {setup.modelCapabilities?.[ref]?.endpoint}
                      </option>
                    ))}
                </select>,
                tr(
                  '先添加并接入使用 127.0.0.1 或 [::1] 的兼容服务。选定后仅允许该接收地址和模型，成员和摘要也受限制。标为仅本机阅读的材料始终不会发送。',
                ),
              )}
            <p className="explain">
              {tr('生效状态')}　
              {effective.localOnly
                ? tr('仅本机阅读')
                : effective.allowedLocalModel
                  ? tr('仅指定本机模型') + ' · ' + modelLabel(setup, effective.allowedLocalModel)
                  : tr('模型调用前仍需按材料授权')}
            </p>
            <p className="hint">
              {tr(
                '单份文献可在“原文与共读”中撤回授权。已发出的内容无法收回。未选批注与私人问题不随计划发送。扫描件请先在本机添加文字层。',
              )}
            </p>
          </>
        )
      case '上下文与用量':
        return (
          <>
            <LcmCenter
              key={w}
              workspaceId={w}
              setup={setup}
              available={!!lcm}
              online={online}
              localOnly={effective.localOnly}
              allowedLocalModel={effective.allowedLocalModel}
              initialSessionId={initialSessionId}
            />
            {field(
              'limit',
              tr('每次研究的调用上限'),
              <input
                type="number"
                min={1}
                max={5000}
                aria-label={tr('每次研究的调用上限')}
                value={values.limit ?? inherited?.limit ?? ''}
                placeholder={tr('首次开工时填写')}
                onChange={(e) => change({ limit: e.target.value ? Number(e.target.value) : undefined })}
              />,
              tr('当前生效 {limit}。应用、项目和本次计划取较低值。收尾与成员共用额度。').replace(
                '{limit}',
                effective.limit
                  ? tr('{count} 次').replace('{count}', String(effective.limit))
                  : tr('开工时指定有限上限'),
              ),
            )}
            {field(
              'warnRemaining',
              tr('剩余额度提醒'),
              <input
                aria-label={tr('剩余额度提醒')}
                type="number"
                min={0}
                max={5000}
                value={values.warnRemaining ?? inherited?.warnRemaining ?? 1}
                onChange={(e) => change({ warnRemaining: Number(e.target.value) })}
              />,
              tr('剩余调用次数达到这一数值时提示。'),
            )}
            {w && <Usage wid={w} />}
            {field(
              'terms',
              tr('术语与约定'),
              <textarea
                aria-label={tr('术语与约定')}
                value={values.terms ?? inherited?.terms ?? ''}
                maxLength={4000}
                onChange={(e) => change({ terms: e.target.value })}
                placeholder={tr('例如本文里的“户”只指在册户。')}
              />,
              tr('供本人查阅，不自动交给模型或独立初读者。请仅把本轮需要的内容复制到问题中。'),
            )}
            <button
              className="secondary"
              onClick={() =>
                void navigator.clipboard.writeText(effective.terms).then(
                  () => notice(tr('已复制生效的术语与约定')),
                  () => warn(tr('无法复制，请手动选择文字。')),
                )
              }
              disabled={!effective.terms}
            >
              {tr('复制当前约定')}
            </button>
          </>
        )
      case '连接与集成':
        return (
          <>
            <p className="explain">
              {tr('浏览精选研究方法、管理版本，从本机 Zotero 选择文献，或配置 Web 服务与 MCP 多账户。')}
            </p>
            <div className="prefs-actions">
              <button className="primary" disabled={!canMarket} onClick={() => canSwitch() && onMarketplace('connections')}>
                {tr('管理文献与 MCP 连接')}
              </button>
              <button className="secondary" disabled={!canMarket} onClick={() => canSwitch() && onMarketplace()}>
                {tr('打开插件市场')}
              </button>
              <button className="secondary" disabled={!canMarket} onClick={() => canSwitch() && onMarketplace('skills')}>
                {tr('技能操作目录')}
              </button>
            </div>
            <p className="hint">
              {tr('57 项技能操作按支持状态分类；变更先预览确认，远端同步核对精确目标，未知回执不自动重发。')}
            </p>
          </>
        )
      case '数据与维护':
        return (
          <>
            {onLinks && (
              <div className="prefs-actions">
                <button className="secondary" onClick={() => canSwitch() && onLinks()}>
                  {tr('连接已有 CLI 项目')}
                </button>
              </div>
            )}
            {setup.supportsMigration && <HistoryImport key={w} workspace={w} />}
            <DesktopUpdates locale={language} />
            <DataTools setup={setup} reload={reload} />
          </>
        )
    }
  }
  return (
    <Dialog title={tr('设置')} close={() => canSwitch() && close()} wide>
      <div className="prefs-center">
        <aside>
          <label className="prefs-query">
            <Search />
            <input
              aria-label={tr('搜索设置')}
              type="search"
              value={query}
              onChange={(e) => search(e.target.value)}
              placeholder={tr('搜索设置')}
            />
          </label>
          <div className="prefs-nav">
            {visible.map(([title, Icon]) => (
              <button
                key={title}
                aria-current={title === current ? 'page' : undefined}
                onClick={() => select(title)}
              >
                <Icon />
                {tr(title)}
              </button>
            ))}
          </div>
        </aside>
        <div className="prefs-main">
          <header>
            <h3>{tr(current || '没有匹配的设置')}</h3>
            {w && (
              <div className="prefs-scope">
                {(['app', 'project'] as const).map((s) => (
                  <button
                    key={s}
                    aria-pressed={scope === s}
                    onClick={() => {
                      if (scope !== s && canSwitch()) {
                        choose(s)
                        edit(undefined)
                        warn('')
                      }
                    }}
                  >
                    {tr(s === 'app' ? '应用' : '项目')}
                  </button>
                ))}
              </div>
            )}
          </header>
          <div className="prefs-caption">
            {!w
                ? tr('应用默认值 · 创建或打开项目后，可单独调整项目设置')
                : scope === 'app'
                  ? tr('应用默认值 · 生效于未覆盖的项目')
                  : tr('项目 · {name}').replace('{name}', projectName)}
          </div>
          <fieldset disabled={busy} className="prefs-pane">
            {pane()}
          </fieldset>
          {problem && <Alert text={problem} />}
          {draft && (
            <div className="prefs-footer">
              <button
                className="text-btn"
                disabled={busy}
                onClick={() => {
                  edit(undefined)
                  warn('')
                  void reload()
                }}
              >
                {tr('放弃修改并刷新')}
              </button>
              <button className="primary" disabled={busy} onClick={() => void save()}>
                {scope === 'app' ? tr('保存应用偏好') : tr('保存项目偏好')}
              </button>
            </div>
          )}
        </div>
      </div>
    </Dialog>
  )
}

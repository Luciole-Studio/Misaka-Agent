import { tr } from './locale'
import { useState } from 'react'
import {
  BookOpen,
  BookmarkCheck,
  ChevronRight,
  CircleCheck,
  Download,
  Library,
  RefreshCw,
  RotateCcw,
  Search,
} from 'lucide-react'
import { api, cache, err, paths, url, useGet, type Setup } from './api'
import { useWorkspaceSkills, workspaceMarketPath } from './useWorkspaceSkills'
import { Dialog } from './Panels'
import { Connections } from './MarketConnections'
import { SkillDiscovery, useRecommendations, type Discovery } from './SkillDiscovery'
import { SkillOperations } from './SkillOperations'
import { ToolBindings } from './ToolBindings'
import './market.css'

export type MethodChoice = { id: string; version: string; role: string; title?: string; digest?: string }
type Method = {
  source?: 'github' | 'personal'
  location?: string
  repo?: string
  license?: string
  requires?: string[]
  id: string
  title: string
  category: string
  inputs: string
  result: string
  example: string
  instruction: string
  revision: string
  latest: string
  hashes: Record<string, string>
}
type Installed = { version: string; digest: string; enabled: boolean; role: string; previous?: string }
export type Catalog = {
  github?: Discovery
  revision: number
  catalog: Method[]
  installed: Record<string, Installed>
  history: (MethodChoice & { action: string; at: string })[]
}
const marketPath = workspaceMarketPath
const coordinatorRole = '总管'
const roleText = (role: string) => (role === coordinatorRole ? tr(coordinatorRole) : role)
const available = (entry: Installed | undefined, roles: string[]) =>
  entry?.enabled && (!entry.role || roles.includes(entry.role))

export function MethodPicker({
  w,
  members,
  value,
  onChange,
}: {
  w: string
  members: string[]
  value?: MethodChoice | null
  onChange: (m: MethodChoice | null) => void
}) {
  const { data, storeData, catalog: catalogList, installedMap, error, refetch } = useWorkspaceSkills(w)
  const roles = [coordinatorRole, ...members]
  const options = catalogList.filter((m) => available(installedMap[m.id], roles))
  const current = options.find((m) => m.id === value?.id)
  const item = current && installedMap[current.id]
  const stale =
    value &&
    (data || storeData) &&
    (!item ||
      item.version !== value.version ||
      !roles.includes(value.role) ||
      (item.role && item.role !== value.role) ||
      (value.digest && item.digest !== value.digest))
  function choose(id: string, target?: string) {
    const method = options.find((m) => m.id === id)
    const entry = installedMap[id]
    onChange(
      method && entry
        ? {
            id,
            title: method.title,
            role: entry.role || target || coordinatorRole,
            version: entry.version,
            digest: entry.digest,
          }
        : null,
    )
  }
  return (
    <section className="desk-rule">
      <div className="desk-line">
        <h3>{tr('研究方法')}</h3>
        <span className="desk-caption">{tr('可选 · 本次研究')}</span>
      </div>
      {error && (
        <p className="desk-caution">
          {err(error)}{' '}
          <button type="button" className="text-btn" onClick={() => void refetch()}>
            {tr('重新检查')}
          </button>
        </p>
      )}
      {data && !options.length && (
        <p className="desk-caption">{tr('在插件市场为这个项目安装或启用读法。也可以直接研究。')}</p>
      )}
      {(options.length > 0 || value) && (
        <div className="market-choice">
          <select
            aria-label={tr('本次研究方法')}
            value={stale ? 'pending' : (value?.id ?? '')}
            onChange={(e) => choose(e.target.value)}
          >
            <option value="">{tr('不附加方法')}</option>
            {stale && (
              <option value="pending" disabled>
                {tr('请重新选择')}
              </option>
            )}
            {options.map((m) => (
              <option key={m.id} value={m.id}>
                {m.title} · {(installedMap[m.id]?.version ?? '').slice(0, 10)}
              </option>
            ))}
          </select>
          {value && item && !stale && (
            <select
              aria-label={tr('使用方法的成员')}
              value={value.role}
              onChange={(e) => choose(value.id, e.target.value)}
            >
              {roles
                .filter((r) => !item.role || r === item.role)
                .map((r) => (
                  <option key={r}>{roleText(r)}</option>
                ))}
            </select>
          )}
        </div>
      )}
      {stale && <p className="desk-caution">{tr('方法版本、授权或成员已变化，请重新选择方法或取消。')}</p>}
      {current && value && !stale && (
        <p className="desk-caption">
          {tr('{result}。仅附在{role}的正式步骤，不交给独立初读者。')
            .replace('{result}', current.result)
            .replace('{role}', roleText(value.role))}
          {current.requires?.length
            ? tr('包括 {requirements}。工具往返可能增加请求，每次对外写入须另行确认。').replace(
                '{requirements}',
                current.requires.join('、'),
              )
            : tr('不会额外发起模型请求。')}
        </p>
      )}
    </section>
  )
}

export function SkillPicker({
  w,
  initial,
  onChoose,
  close,
  inline = false,
}: {
  w: string
  initial: MethodChoice[]
  onChoose: (method: MethodChoice, needsResearch: boolean) => void
  close: () => void
  inline?: boolean
}) {
  const { data, catalog, installedMap, error, refetch } = useWorkspaceSkills(w)
  const choices: Array<MethodChoice & { research: boolean }> = []
  for (const method of catalog) {
    const installed = installedMap[method.id]
    if (!installed?.enabled) continue
    choices.push({
      id: method.id,
      title: method.title,
      role: installed.role || coordinatorRole,
      version: installed.version,
      digest: installed.digest,
      research: !!method.requires?.length || (!!installed.role && installed.role !== coordinatorRole),
    })
  }
  const content = (
    <>
      <p className="explain">{tr('只列出此项目已启用的方法。选择后填入输入框，不会调用模型。')}</p>
      {error && <p role="alert">{err(error)}</p>}
      {data && !choices.length && (
        <p className="hint">{tr('没有已启用的方法，请先到插件市场安装或启用。')}</p>
      )}
      <div className="doclist method-list">
        {choices.map(({ research, ...method }) => (
          <button
            key={method.id}
            className="result"
            disabled={initial.some((item) => item.id === method.id)}
            onClick={() => onChoose(method, research)}
          >
            <span>
              <b>{method.title}</b>
              <small>
                {method.version} · {method.role}
                {research ? ' · ' + tr('用于研究计划') : ' · ' + tr('用于对话')}
              </small>
            </span>
            <ChevronRight />
          </button>
        ))}
      </div>
      <div className="foot">
        <button className="secondary" onClick={() => void refetch()}>
          <RefreshCw /> {tr('重新检查')}
        </button>
        <button className="primary" onClick={close}>
          {tr('完成')}
        </button>
      </div>
    </>
  )
  return inline ? (
    <div className="drawer-stack">{content}</div>
  ) : (
    <Dialog title={tr('使用研究方法')} close={close} wide>
      {content}
    </Dialog>
  )
}

const actions: Record<string, string> = {
  install: '安装',
  update: '更新',
  rollback: '回退',
  enable: '启用',
  disable: '停用',
  restrict: '设置成员',
  remove: '移除',
}
const actionText = (action: string) => tr(actions[action] || action)
const completedActions: Record<string, string> = {
  install: '已安装',
  update: '已更新',
  rollback: '已回退',
  enable: '已启用',
  disable: '已停用',
  restrict: '已设置成员',
  remove: '已移除',
}
type Tab = 'discover' | 'all' | 'github' | 'personal' | 'installed' | 'updates' | 'skills' | 'connections'
const tabLabels: Record<Tab, string> = {
  discover: '发现',
  all: '全部插件',
  github: 'GitHub 技能',
  personal: '私人方法',
  installed: '已安装',
  updates: '更新与审核',
  skills: '技能操作',
  connections: '资料连接',
}
const tabText = (tab: Tab) => tr(tabLabels[tab])
type Props = {
  connectionsFirst?: boolean
  initialConnection?: string
  initialTab?: string
  w: string
  close: () => void
  onImport: (ids: string[]) => void
}
export function Marketplace({ w, close, onImport, connectionsFirst, initialConnection, initialTab }: Props) {
  return (
    <Dialog title={tr('插件市场')} wide close={close}>
      <MarketContent
        connectionsFirst={connectionsFirst}
        key={w + ':' + (initialTab || '')}
        w={w}
        initialConnection={initialConnection}
        initialTab={initialTab}
        onImport={onImport}
      />
    </Dialog>
  )
}

export function MarketContent({
  w,
  onImport,
  connectionsFirst,
  initialConnection,
  initialTab,
}: Omit<Props, 'close'>) {
  const path = marketPath(w)
  const { data, error, refetch } = useGet<Catalog>(path, !!w)
  const feed = useRecommendations(path, data?.github)
  const [tab, setTab] = useState<Tab>(() => {
    const requested = initialTab as Tab | undefined
    if (requested && requested in tabLabels) return requested
    return connectionsFirst ? 'connections' : 'discover'
  })
  const [query, search] = useState('')
  const [subject, filter] = useState('')
  const [selected, select] = useState('')
  const [busy, lock] = useState(false)
  const [note, setNote] = useState('')
  const [problem, setProblem] = useState('')
  const [confirm, ask] = useState('')
  const setup = useGet<Setup>(paths.setup + (w ? '?workspaceId=' + url(w) : ''), !!w)
  const active = data?.catalog.find((m) => m.id === selected)
  const item = data?.installed[selected]
  const InstalledIcon = item?.enabled ? CircleCheck : BookmarkCheck
  function open(id: string) {
    select(id)
    ask('')
    setNote('')
    setProblem('')
  }
  async function change(action: string, options: { version?: string; role?: string } = {}) {
    if (!active || !data || busy) return
    if (['remove', 'disable', 'update', 'rollback'].includes(action) && confirm !== action) {
      ask(action)
      setNote('')
      return
    }
    lock(true)
    setNote('')
    setProblem('')
    try {
      const result = await api.post<Catalog>(path, {
        revision: data.revision,
        id: selected,
        action,
        ...options,
      })
      cache.setQueryData([path], result)
      setNote(
        tr(completedActions[action] || action) +
          ' · ' +
          active.title +
          (result.installed[selected] ? ' ' + result.installed[selected].version.slice(0, 10) : ''),
      )
    } catch (e) {
      setProblem(err(e))
      await refetch()
    } finally {
      lock(false)
      ask('')
    }
  }
  const visible =
    data?.catalog.filter((m) => {
      const local = data.installed[m.id]
      if (tab === 'installed' && !local) return false
      if (tab === 'updates' && (!local || (local.version === m.latest && !local.previous && !m.source)))
        return false
      if (
        tab === 'discover' &&
        !query &&
        !subject &&
        !['argument', 'symptomatic', 'sources', 'literature'].includes(m.id)
      )
        return false
      return (
        (!subject || subject === m.category) &&
        [m.title, m.inputs, m.result, m.example, m.category, m.repo]
          .join(' ')
          .toLowerCase()
          .includes(query.trim().toLowerCase())
      )
    }) ?? []
  const tabs: Tab[] = [
    'discover',
    'all',
    ...(data?.github ? (['github', 'personal'] as Tab[]) : []),
    'installed',
    'updates',
    'skills',
    'connections',
  ]
  const community = data?.github && (
    <SkillDiscovery
      key={tab + selected}
      w={w}
      path={path}
      data={data}
      tab={tab}
      tabLabel={tabText(tab)}
      feed={feed}
      installed={selected}
      onSelect={(id) => {
        setTab('installed')
        open(id)
      }}
    />
  )
  const memberRoles = [
    ...new Set(
      [coordinatorRole, ...(setup.data?.sisters ?? []), item?.role].filter((role): role is string => !!role),
    ),
  ]
  return (
    <div className="market">
      <nav aria-label={tr('插件市场分区')}>
        {tabs.map((id) => (
          <button
            key={id}
            disabled={busy}
            aria-pressed={tab === id}
            onClick={() => {
              setTab(id)
              open('')
              filter('')
              search('')
            }}
          >
            {tabText(id)}
          </button>
        ))}
      </nav>
      {tab === 'connections' ? (
        <Connections w={w} initialConnection={initialConnection} onImport={onImport} />
      ) : (
        <>
          {error && (
            <p role="alert">
              {err(error)}{' '}
              <button className="text-btn" onClick={() => void refetch()}>
                {tr('重试')}
              </button>
            </p>
          )}
          {!data && !error && <p className="hint">{tr('正在读取本机目录…')}</p>}
          {tab === 'skills' ? (
            <SkillOperations
              w={w}
              localOnly={!!setup.data?.preferences?.localOnly}
              onPrivateMethods={data?.github ? () => setTab('personal') : undefined}
            />
          ) : (
            data &&
            (active ? (
              <fieldset disabled={busy} className="market-detail">
                <button className="text-btn" onClick={() => open('')}>
                  {tr('‹ 返回{tab}').replace('{tab}', tabText(tab))}
                </button>
                <div className="market-heading">
                  <BookOpen />
                  <h3>{active.title}</h3>
                  {item && (
                    <span>
                      <InstalledIcon />
                      {item.version.slice(0, 10)} · {item.enabled ? tr('已启用') : tr('已停用')}
                    </span>
                  )}
                </div>
                <p>{active.result}</p>
                {active.source ? (
                  <div>
                    <p>
                      <b>{tr('来源')}</b>　{active.repo || tr('私人方法')} · {active.license}
                    </p>
                    {community}
                    {item && !!active.requires?.length && (
                      <ToolBindings
                        w={w}
                        skillId={active.id}
                        digest={item.digest}
                        requires={active.requires}
                      />
                    )}
                  </div>
                ) : (
                  <>
                    <div className="market-sample">
                      <small>{tr('示例问题')}</small>
                      <p>{active.example}</p>
                    </div>
                    <p>
                      <b>{tr('适用材料')}</b>　{active.inputs}
                    </p>
                    <p>
                      <b>{tr('来源和作者')}</b>　{tr('Misaka Desktop · 随应用提供的离线方法')}
                    </p>
                    <p>
                      <b>{tr('权限')}</b>　
                      {tr(
                        '只在指定成员本来就能看到的研究步骤中添加文字指导。不执行脚本、不额外联网或写入文件。不会新增调用，输入可能变长。',
                      )}
                    </p>
                    <p>
                      <b>{tr('实际指导')}</b>　{active.instruction}
                      {(!item || item.version === active.latest) && active.revision}
                    </p>
                    <p>
                      <b>{tr('{version} 版新增').replace('{version}', active.latest)}</b>　{active.revision}
                    </p>
                    <p className="hint">
                      {tr('Skills Hub 内容校验')}　{item?.digest ?? active.hashes[active.latest]}
                    </p>
                  </>
                )}
                {item && (
                  <label>
                    {tr('本项目可用成员')}
                    <select
                      value={confirm === 'restrict' ? note : item.role}
                      onChange={(e) => {
                        ask('restrict')
                        setNote(e.target.value)
                      }}
                    >
                      <option value="">{tr('总管和正式成员')}</option>
                      {memberRoles.map((r) => (
                        <option key={r}>{roleText(r)}</option>
                      ))}
                    </select>
                  </label>
                )}
                {confirm ? (
                  <div className="market-sample">
                    <p>
                      {confirm === 'restrict'
                        ? tr('改为「{role}」。此前方法授权将失效。').replace(
                            '{role}',
                            note || tr('总管和正式成员'),
                          )
                        : confirm === 'update' || confirm === 'rollback'
                          ? tr('将切换到 {version} 版。权限不变，已建立的研究继续使用原版。').replace(
                              '{version}',
                              confirm === 'update' ? active.latest : (item?.previous ?? ''),
                            )
                          : tr('会使依赖此方法的计划和研究失去方法授权，已保存稿件依然可读。')}
                    </p>
                    <div className="market-buttons">
                      <button
                        className="secondary"
                        onClick={() => {
                          ask('')
                          setNote('')
                        }}
                      >
                        {tr('取消')}
                      </button>
                      <button
                        className="primary"
                        onClick={() => void change(confirm, confirm === 'restrict' ? { role: note } : {})}
                      >
                        {tr('确认{action}').replace('{action}', actionText(confirm))}
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="market-buttons">
                    {!item ? (
                      <>
                        <button className="primary" onClick={() => void change('install')}>
                          <Download />
                          {tr('安装到当前项目 · {version}').replace('{version}', active.latest)}
                        </button>
                        <button
                          className="secondary"
                          onClick={() => void change('install', { version: '1.0' })}
                        >
                          {tr('安装基础版 1.0')}
                        </button>
                      </>
                    ) : (
                      <>
                        <button
                          className="secondary"
                          onClick={() => void change(item.enabled ? 'disable' : 'enable')}
                        >
                          {item.enabled ? tr('停用') : tr('启用')}
                        </button>
                        {item.version !== active.latest && (
                          <button className="primary" onClick={() => void change('update')}>
                            <RefreshCw />
                            {tr('更新到 {version}').replace('{version}', active.latest)}
                          </button>
                        )}
                        {item.previous && !active.source && (
                          <button className="secondary" onClick={() => void change('rollback')}>
                            <RotateCcw />
                            {tr('回退到 {version}').replace('{version}', item.previous)}
                          </button>
                        )}
                        <button className="text-btn" onClick={() => void change('remove')}>
                          {tr('从项目移除')}
                        </button>
                      </>
                    )}
                  </div>
                )}
                {!!note && !confirm && <p role="status">{note}</p>}
                {problem && <p role="alert">{problem}</p>}
                {item?.enabled && (
                  <p className="hint">
                    {tr('到「新建研究 → 研究方法」选择本次要用的方法与成员。安装不会自动发送材料。')}
                  </p>
                )}
              </fieldset>
            ) : tab === 'github' || tab === 'personal' ? (
              community
            ) : (
              <>
                <div className="market-tools">
                  <div className="search">
                    <Search />
                    <input
                      type="search"
                      aria-label={tr('搜索研究方法')}
                      placeholder={tr('按问题、材料或方法搜索')}
                      value={query}
                      onChange={(e) => search(e.target.value)}
                    />
                  </div>
                  <select
                    aria-label={tr('研究方法分类')}
                    value={subject}
                    onChange={(e) => filter(e.target.value)}
                  >
                    <option value="">{tr('全部分类')}</option>
                    {[...new Set(data.catalog.map((m) => m.category))].map((c) => (
                      <option key={c}>{c}</option>
                    ))}
                  </select>
                </div>
                {tab === 'discover' && !query && !subject && (
                  <button className="market-feature" onClick={() => setTab('connections')}>
                    <Library />
                    <span>
                      <b>{tr('从 Zotero 或文件夹带入文献')}</b>
                      <small>{tr('选择题录、附件与批注，在本机导入项目。')}</small>
                    </span>
                    <ChevronRight />
                  </button>
                )}
                <p className="hint">
                  {tab === 'discover' ? tr('精选读法 ·') + ' ' : ''}
                  {tr('本机目录 · 按项目管理 · 研究时自行选用')}
                </p>
                <div className="market-grid">
                  {visible.map((m) => {
                    const current = data.installed[m.id]
                    return (
                      <button className="market-card" key={m.id} onClick={() => open(m.id)}>
                        <span>
                          <small>{m.category}</small>
                          <small>
                            {current
                              ? (current.enabled ? tr('已启用') : tr('已停用')) +
                                ' · ' +
                                current.version.slice(0, 10)
                              : 'v' + m.latest}
                          </small>
                        </span>
                        <b>{m.title}</b>
                        <p>{m.result}</p>
                      </button>
                    )
                  })}
                </div>
                {tab === 'discover' && !query && !subject && community}
                {!visible.length && (
                  <p className="hint">
                    {tab === 'updates'
                      ? tr('暂无匹配的更新或可回退版本。')
                      : tab === 'installed'
                        ? tr('未找到已安装的方法。')
                        : tr('没有匹配的研究方法。')}
                  </p>
                )}
                {tab === 'updates' && (
                  <div>
                    <h3>{tr('项目操作记录')}</h3>
                    {data.history.map((h, i) => (
                      <p key={i} className="hint">
                        {new Date(h.at).toLocaleString()}　{actionText(h.action)} ·{' '}
                        {data.catalog.find((m) => m.id === h.id)?.title} {h.version.slice(0, 10)}　{h.role}
                      </p>
                    ))}
                    {!data.history.length && <p className="hint">{tr('尚无操作记录。')}</p>}
                  </div>
                )}
              </>
            ))
          )}
        </>
      )}
    </div>
  )
}

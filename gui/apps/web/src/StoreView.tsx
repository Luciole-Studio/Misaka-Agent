import { credentialInDraft } from './recovery'
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  Bookmark,
  Boxes,
  CheckCircle2,
  Compass,
  Globe,
  HardDrive,
  Package,
  Plug,
  Search,
  Sparkles,
  Wrench,
} from 'lucide-react'
import {
  api,
  err,
  paths,
  refresh,
  url,
  useGet,
  type Notify,
  type Setup,
  type StoreCatalog,
  type StoreItem,
} from './api'
import { ConnectionsView } from './ConnectionsView'
import { SkillOperations } from './SkillOperations'
import { StoreDetailDrawer } from './StoreDetailDrawer'
import { tr, useLocale } from './locale'
import './store.css'

export type StoreViewTab = 'discover' | 'installed' | 'personal' | 'connections' | 'advanced'
export type StoreSourceFilter = 'all' | 'builtin' | 'bundled' | 'community'

export interface StoreViewProps {
  w: string
  initialView?: StoreViewTab
  initialConnection?: string
  suspendedByModal?: boolean
  drawerOpen?: boolean
  onOpenDetail?: () => void
  onImport: (ids: string[]) => void
  notice: Notify
}

export function StoreView({
  w,
  initialView = 'discover',
  initialConnection,
  suspendedByModal = false,
  drawerOpen = false,
  onOpenDetail,
  onImport,
  notice,
}: StoreViewProps) {
  useLocale()
  const [view, setView] = useState<StoreViewTab>(initialView)
  const [source, setSource] = useState<StoreSourceFilter>('all')
  const [expanded, setExpanded] = useState(false)
  const searchSeq = useRef(0)
  const [category, setCategory] = useState('')
  const [query, setQuery] = useState('')
  const [remoteItems, setRemoteItems] = useState<StoreItem[]>([])
  const [searchingOnline, setSearchingOnline] = useState(false)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [returnFocusEl, setReturnFocusEl] = useState<HTMLElement | null>(null)
  const [tapRepo, setTapRepo] = useState('')
  const [tapPath, setTapPath] = useState('skills/')
  const [creatingPersonal, setCreatingPersonal] = useState(false)
  const [personalTitle, setPersonalTitle] = useState('')
  const [personalInstruction, setPersonalInstruction] = useState('')
  const [savingPersonal, setSavingPersonal] = useState(false)
  const listScrollRef = useRef<HTMLDivElement>(null)

  const catalogQ = useGet<StoreCatalog>(paths.storeCatalog(w), !!w)
  const setupQ = useGet<Setup>(paths.setup + (w ? '?workspaceId=' + url(w) : ''), !!w)
  const tapsQ = useGet<{ taps: Array<{ repo: string; path?: string }> }>(
    paths.storeTaps(w),
    !!w && view === 'advanced',
  )

  const data = catalogQ.data
  const categories = useMemo(() => {
    const priority = (name: string) => /[\u3400-\u9fff]/.test(name) ? 0 : ['research', 'writing', 'productivity'].includes(name) ? 1 : 2
    return [...(data?.categories ?? [])].sort((a, b) => priority(a) - priority(b))
  }, [data?.categories])
  const localOnly = Boolean(data?.localOnly || setupQ.data?.preferences?.localOnly)

  useEffect(() => {
    if (drawerOpen) setSelectedId(null)
  }, [drawerOpen])

  useEffect(() => {
    if (localOnly && source === 'community') setSource('all')
  }, [localOnly, source])

  useEffect(() => {
    searchSeq.current++
    setSearchingOnline(false)
    setRemoteItems([])
  }, [w, localOnly, query])

  const allItems = useMemo(() => {
    const base = data?.items ?? []
    if (!remoteItems.length) return base
    const seen = new Set(base.map((i) => i.id))
    return [...base, ...remoteItems.filter((i) => !seen.has(i.id))]
  }, [data?.items, remoteItems])

  const visibleItems = useMemo(() => {
    const q = query.trim().toLowerCase()
    return allItems.filter((item) => {
      if (view === 'installed' && !item.installed) return false
      if (view === 'personal' && item.origin !== 'personal' && !item.id.startsWith('my-')) return false
      if (source !== 'all' && item.source !== source) return false
      if (category && item.category !== category) return false
      if (localOnly && item.isUpstreamStub) return false
      if (!q) return true
      return [
        item.id,
        item.title,
        item.name,
        item.description,
        item.category,
        item.inputs,
        item.example,
        ...(item.tags || []),
      ]
        .join(' ')
        .toLowerCase()
        .includes(q)
    })
  }, [allItems, view, source, category, query, localOnly])

  const selectedItem = useMemo(
    () => (selectedId ? allItems.find((i) => i.id === selectedId) ?? null : null),
    [allItems, selectedId],
  )

  async function runOnlineSearch() {
    if (localOnly || searchingOnline || !query.trim()) return
    const request = ++searchSeq.current
    setSearchingOnline(true)
    try {
      const res = await api.post<{ items: StoreItem[]; onlineBlocked?: boolean }>(
        paths.storeSearch(w),
        { query: query.trim(), source, category, online: true, limit: 40 },
      )
      if (request !== searchSeq.current) return
      setRemoteItems(res.items || [])
      if (res.onlineBlocked) notice(tr('仅本机模式已停用在线搜索。'), true)
    } catch (e) {
      if (request === searchSeq.current) notice(err(e), true)
    } finally {
      if (request === searchSeq.current) setSearchingOnline(false)
    }
  }

  async function addTap() {
    if (!tapRepo.trim()) return
    try {
      await api.post(paths.storeTaps(w), { repo: tapRepo.trim(), path: tapPath.trim() || 'skills/' })
      setTapRepo('')
      await tapsQ.refetch()
      notice(tr('已添加自定义技能源'))
    } catch (e) {
      notice(err(e), true)
    }
  }

  async function removeTap(repo: string) {
    try {
      await api.del(paths.storeTaps(w), { repo })
      await tapsQ.refetch()
      notice(tr('已移除自定义技能源'))
    } catch (e) {
      notice(err(e), true)
    }
  }

  async function savePersonalMethod() {
    if (savingPersonal || !personalTitle.trim() || !personalInstruction.trim()) return
    if (credentialInDraft(personalTitle) || credentialInDraft(personalInstruction)) {
      notice(tr('可能含有密钥，移除后重试。'), true)
      return
    }
    setSavingPersonal(true)
    try {
      const preview = await api.post<{ id: string; version?: string; digest: string }>(
        '/workspaces/' + url(w) + '/market/preview',
        {
          source: 'personal',
          title: personalTitle.trim(),
          instruction: personalInstruction.trim(),
          tools: [],
        },
      )
      await api.post(paths.storeInstall(w), {
        id: preview.id,
        action: 'install',
        ...(preview.version ? { version: preview.version } : {}),
        digest: preview.digest,
        trustConfirmed: false,
      })
      await refresh(paths.storeCatalog(w), '/workspaces/' + url(w) + '/market')
      const createdTitle = personalTitle.trim()
      setPersonalTitle('')
      setPersonalInstruction('')
      setCreatingPersonal(false)
      notice(tr('已创建并启用我的方法：{name}').replace('{name}', createdTitle))
    } catch (e) {
      notice(err(e), true)
    } finally {
      setSavingPersonal(false)
    }
  }

  const counts = data?.counts

  return (
    <div className="store-shell market-canvas">
      <nav className="store-dir" aria-label={tr('市场目录')}>
        <div className="store-dir-group">
          <h3 className="store-dir-heading">{tr('视图')}</h3>
          <button
            type="button"
            className="store-dir-item"
            aria-current={view === 'discover' ? 'true' : undefined}
            onClick={() => setView('discover')}
          >
            <Compass />
            <span>{tr('发现全部')}</span>
          </button>
          <button
            type="button"
            className="store-dir-item"
            aria-current={view === 'installed' ? 'true' : undefined}
            onClick={() => setView('installed')}
          >
            <CheckCircle2 />
            <span>{tr('已安装')}</span>
            {counts && <span className="store-dir-count">{counts.installed}</span>}
          </button>
          <button
            type="button"
            className="store-dir-item"
            aria-current={view === 'personal' ? 'true' : undefined}
            onClick={() => setView('personal')}
          >
            <Bookmark />
            <span>{tr('我的方法')}</span>
          </button>
          <button
            type="button"
            className="store-dir-item"
            aria-current={view === 'connections' ? 'true' : undefined}
            onClick={() => {
              setSelectedId(null)
              setView('connections')
            }}
          >
            <Plug />
            <span>{tr('连接与集成')}</span>
          </button>
        </div>

        {(view === 'discover' || view === 'installed' || view === 'personal') && (
          <>
            <div className="store-dir-group">
              <h3 className="store-dir-heading">{tr('来源')}</h3>
              <button
                type="button"
                className="store-dir-item"
                aria-pressed={source === 'all'}
                onClick={() => setSource('all')}
              >
                <Boxes />
                <span>{tr('全部来源')}</span>
              </button>
              <button
                type="button"
                className="store-dir-item"
                aria-pressed={source === 'builtin'}
                onClick={() => setSource('builtin')}
              >
                <Sparkles />
                <span>{tr('内置精选')}</span>
                {counts && <span className="store-dir-count">{counts.builtin}</span>}
              </button>
              <button
                type="button"
                className="store-dir-item"
                aria-pressed={source === 'bundled'}
                onClick={() => setSource('bundled')}
              >
                <HardDrive />
                <span>{tr('随包离线')}</span>
                {counts && (
                  <span className="store-dir-count">{counts.bundledOffline + counts.bundledScripts}</span>
                )}
              </button>
              {!localOnly && (
                <button
                  type="button"
                  className="store-dir-item"
                  aria-pressed={source === 'community'}
                  onClick={() => setSource('community')}
                >
                  <Globe />
                  <span>{tr('社区多源')}</span>
                </button>
              )}
            </div>

            {data && data.categories.length > 0 && (
              <div className="store-dir-group">
                <h3 className="store-dir-heading">{tr('分类')}</h3>
                <button
                  type="button"
                  className="store-dir-item"
                  aria-pressed={category === ''}
                  onClick={() => setCategory('')}
                >
                  <span>{tr('全部分类')}</span>
                </button>
                {categories.filter((cat, index) => expanded || index < 14 || cat === category).map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    className="store-dir-item"
                    aria-pressed={category === cat}
                    onClick={() => setCategory(cat)}
                  >
                    <Package />
                    <span>{cat}</span>
                  </button>
                ))}
                {categories.length > 14 && (
                  <button
                    type="button"
                    className="store-dir-item"
                    aria-expanded={expanded}
                    onClick={() => setExpanded(!expanded)}
                  >
                    {expanded ? tr('收起') : tr('展开全部 {count} 个分类').replace('{count}', String(categories.length))}
                  </button>
                )}
              </div>
            )}
          </>
        )}

        <div className="store-dir-foot">
          <button
            type="button"
            className="store-dir-item"
            aria-current={view === 'advanced' ? 'true' : undefined}
            onClick={() => {
              setSelectedId(null)
              setView(view === 'advanced' ? 'discover' : 'advanced')
            }}
          >
            <Wrench />
            <span>{tr('高级运维')}</span>
          </button>
        </div>
      </nav>

      <div className="store-main" ref={listScrollRef}>
        {view === 'connections' ? (
          <ConnectionsView
            w={w}
            initialConnection={initialConnection}
            onImport={onImport}
            notice={notice}
          />
        ) : view === 'advanced' ? (
          <div className="drawer-stack">
            <h3>{tr('高级运维中心')}</h3>
            <p className="hint">
              {tr('管理自定义 GitHub Tap 技能源、角色技能账簿、备份与同步操作。日常安装与启停无需在此操作。')}
            </p>
            <div className="conn-card">
              <strong>{tr('自定义 GitHub 技能源 (Taps)')}</strong>
              <div className="store-toolbar">
                <input
                  aria-label={tr('仓库地址')}
                  placeholder="owner/repo"
                  value={tapRepo}
                  onChange={(e) => setTapRepo(e.target.value)}
                />
                <input
                  aria-label={tr('仓库子目录')}
                  placeholder="skills/"
                  value={tapPath}
                  onChange={(e) => setTapPath(e.target.value)}
                />
                <button type="button" className="secondary" onClick={() => void addTap()}>
                  {tr('添加源')}
                </button>
              </div>
              {(tapsQ.data?.taps ?? []).map((t) => (
                <div key={t.repo} className="row" style={{ justifyContent: 'space-between' }}>
                  <code>
                    {t.repo} ({t.path || 'skills/'})
                  </code>
                  <button type="button" className="text-btn" onClick={() => void removeTap(t.repo)}>
                    {tr('移除')}
                  </button>
                </div>
              ))}
            </div>
            <SkillOperations w={w} localOnly={localOnly} />
          </div>
        ) : (
          <>
            <div className="store-toolbar">
              <div className="store-search">
                <Search size={15} />
                <input
                  type="search"
                  aria-label={tr('搜索插件与技能')}
                  placeholder={tr('搜索方法、随包技能或社区技能')}
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !localOnly && query.trim()) {
                      void runOnlineSearch()
                    }
                  }}
                />
              </div>
              {!localOnly && (
                <button
                  type="button"
                  className="secondary"
                  disabled={searchingOnline || !query.trim()}
                  onClick={() => void runOnlineSearch()}
                >
                  <Globe size={14} />
                  {searchingOnline ? tr('正在检索社区…') : tr('搜索社区')}
                </button>
              )}
              {view === 'personal' && (
                <button
                  type="button"
                  className="primary"
                  onClick={() => setCreatingPersonal((open) => !open)}
                >
                  {creatingPersonal ? tr('取消') : tr('新建我的方法')}
                </button>
              )}
            </div>

            {view === 'personal' && creatingPersonal && (
              <div className="conn-card" style={{ marginBottom: 14 }}>
                <div className="drawer-stack">
                  <label>
                    {tr('方法名称')}
                    <input
                      maxLength={90}
                      value={personalTitle}
                      placeholder={tr('例如，核对访谈中的时间线')}
                      onChange={(e) => setPersonalTitle(e.target.value)}
                    />
                  </label>
                  <label>
                    {tr('方法指导')}
                    <textarea
                      rows={4}
                      maxLength={12000}
                      value={personalInstruction}
                      onChange={(e) => setPersonalInstruction(e.target.value)}
                    />
                  </label>
                  <div className="row" style={{ gap: 8 }}>
                    <button
                      type="button"
                      className="primary"
                      disabled={savingPersonal || !personalTitle.trim() || !personalInstruction.trim()}
                      onClick={() => void savePersonalMethod()}
                    >
                      {tr('保存并启用方法')}
                    </button>
                    <button
                      type="button"
                      className="secondary"
                      disabled={savingPersonal}
                      onClick={() => setCreatingPersonal(false)}
                    >
                      {tr('取消')}
                    </button>
                  </div>
                </div>
              </div>
            )}

            {localOnly && (
              <p className="hint">
                {tr('仅本机模式已开启：社区在线市场与外部上游技能已停用，当前仅展示内置与本机离线技能。')}
              </p>
            )}

            {catalogQ.error && (
              <p role="alert">
                {err(catalogQ.error)}{' '}
                <button type="button" className="text-btn" onClick={() => void catalogQ.refetch()}>
                  {tr('重试')}
                </button>
              </p>
            )}

            {!data && !catalogQ.error && <p className="hint">{tr('正在读取本机技能目录…')}</p>}

            {data && (
              <>
                <div className="store-grid">
                  {visibleItems.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className="store-card"
                      aria-current={selectedId === item.id ? 'true' : undefined}
                      onClick={(e) => {
                        onOpenDetail?.()
                        setReturnFocusEl(e.currentTarget)
                        setSelectedId(item.id)
                      }}
                    >
                      <div className="store-card-top">
                        <span className="store-badge">{item.category}</span>
                        {item.hasScripts && (
                          <span className="store-badge warn">
                            <AlertTriangle size={11} />
                            {tr('含脚本 · 仅文字指导')}
                          </span>
                        )}
                        {item.installed && (
                          <span className="store-badge accent" style={{ marginLeft: 'auto' }}>
                            {item.enabled ? tr('已启用') : tr('已停用')}
                          </span>
                        )}
                      </div>
                      <span className="store-card-title">{item.title}</span>
                      <p className="store-card-desc">{item.description}</p>
                    </button>
                  ))}
                </div>
                {visibleItems.length === 0 && (
                  <p className="hint">
                    {view === 'installed' ? tr('当前项目尚未安装技能或方法。') : tr('没有匹配的技能或研究方法。')}
                  </p>
                )}
              </>
            )}
          </>
        )}
      </div>

      <StoreDetailDrawer
        w={w}
        item={selectedItem}
        members={setupQ.data?.sisters ?? []}
        suspendedByModal={suspendedByModal}
        returnFocusTo={returnFocusEl}
        onClose={() => setSelectedId(null)}
        onOpenConnections={() => {
          setSelectedId(null)
          setView('connections')
        }}
        notice={notice}
      />
    </div>
  )
}

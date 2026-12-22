import { tr } from './locale'
import { useEffect, useRef, useState } from 'react'
import { ChevronRight, Github, Search, ShieldCheck, BookmarkPlus } from 'lucide-react'
import { api, cache, err, useGet } from './api'
import { deskPath, type DeskRun, type DeskState } from './desk/service'
import { ToolBindings } from './ToolBindings'
import type { Catalog } from './Marketplace'

type Entry = {
  id: string
  repo: string
  folder: string
  title: string
  category: string
  result: string
  location: string
  stars?: number
  license?: string
  cached?: string
}
type Settings = { enabled: boolean; hidden: string[]; interests: string[] }
export type Discovery = {
  online: boolean
  entries: Entry[]
  settings: Settings
  refreshed?: string
  retryAt?: string
  warning?: string
  remoteCount?: number
}
type Release = Entry & {
  version: string
  author: string
  licenseFiles?: Record<string, string>
  digest: string
  source: 'github' | 'personal'
  requires: string[]
  blocked: string[]
  findings: string[]
  files: string[]
  texts: Record<string, string>
}
const tools: Record<string, () => string> = {
  'documents.read': () => tr('读项目原文'),
  'citation.lookup': () => tr('核对 DOI'),
  'literature.search': () => tr('查公开文献'),
  'zotero.read': () => tr('读 Zotero'),
  'zotero.create': () => tr('新建 Zotero 条目'),
  'zotero.note': () => tr('新建 Zotero 笔记'),
  'table.calculate': () => tr('本地复算'),
  'files.export': () => tr('项目内另存'),
}
const names = (keys: string[]) => keys.map((k) => tools[k]?.() || k).join(tr('、')) || tr('仅文字指导')
const short = (v: string) => v.slice(0, 10)
type Props = {
  w: string
  path: string
  data: Catalog
  tab: string
  tabLabel: string
  installed?: string
  onSelect: (id: string) => void
}
type Build = { title: string; instruction: string; tools: string[] }
type PreviewRequest =
  | { location: string }
  | { id: string; version: string }
  | ({ source: 'personal' } & Build)
const blank: Build = { title: '', instruction: '', tools: [] }

function fromStudy(r: DeskRun): string {
  const sequence: Record<string, () => string> = {
    cold: () => tr('分别核读原文，独立记录解释及疑点。'),
    evidence: () => tr('逐项定位出处、原句和适用范围。'),
    counter: () => tr('主动寻找相反解释和不符合条件的样本。'),
    draft: () => tr('分段起草并标注关键依据。'),
    review: () => tr('对照原文复查主张、计算及遗漏。'),
    final: () => tr('核对引文，区分可证实的判断与尚未解决的问题。'),
  }
  return [
    ...new Set(
      (r.stages || []).flatMap((s) => {
        const text = sequence[s.kind]?.()
        return text ? [text] : []
      }),
    ),
  ]
    .map((s, i) => String(i + 1) + '. ' + s)
    .join('\n')
}
function Composer({
  w,
  form,
  edit,
  submit,
}: {
  w: string
  form: Build
  edit: (v: Build) => void
  submit: () => void
}) {
  const { data } = useGet<DeskState>(deskPath(w), !!w)
  const studies =
    data?.runs.filter((r) => !r.practice && ['done', 'limited'].includes(r.status) && r.versions?.length) ||
    []
  return (
    <div className="skill-form">
      <h3>{tr('从工作中整理私人方法')}</h3>
      <p className="hint">
        {tr(
          '只提取步骤顺序。不会复制问题、姓名、正文、批注或历史授权。写入的指导将随选中的研究步骤发送，请先检查私人信息。',
        )}
      </p>
      <label>
        {tr('参考项目内的研究')}
        <select
          defaultValue=""
          onChange={(e) => {
            const r = studies.find((row) => row.id === e.target.value)
            if (r) edit({ ...form, instruction: fromStudy(r) })
          }}
        >
          <option value="">{tr('自行编写')}</option>
          {studies.map((r) => (
            <option key={r.id} value={r.id}>
              {r.question.slice(0, 70)}
            </option>
          ))}
        </select>
      </label>
      <label>
        {tr('方法名称')}
        <input
          maxLength={90}
          value={form.title}
          placeholder={tr('例如，核对访谈中的时间线')}
          onChange={(e) => edit({ ...form, title: e.target.value })}
        />
      </label>
      <label>
        {tr('方法指导')}
        <textarea
          rows={6}
          maxLength={12000}
          value={form.instruction}
          onChange={(e) => edit({ ...form, instruction: e.target.value })}
        />
      </label>
      <details>
        <summary>{tr('需要的工具 · {tools}').replace('{tools}', names(form.tools))}</summary>
        <div className="market-grid">
          {Object.entries(tools).map(([key, label]) => (
            <label className="market-selector" key={key}>
              <input
                type="checkbox"
                checked={form.tools.includes(key)}
                onChange={(e) =>
                  edit({
                    ...form,
                    tools: e.target.checked ? [...form.tools, key] : form.tools.filter((k) => k !== key),
                  })
                }
              />
              {label()}
            </label>
          ))}
        </div>
      </details>
      <p className="hint">{tr('同名方法会先预览修订版，确认更新后才切换。')}</p>
      <button className="primary" disabled={!form.title.trim() || !form.instruction.trim()} onClick={submit}>
        {tr('预览私人方法')}
      </button>
    </div>
  )
}

export function useRecommendations(path: string, initial?: Discovery) {
  const [current, set] = useState<Discovery>()
  const [error, problem] = useState('')
  const [busy, lock] = useState(false)
  const request = useRef(0)
  async function sync(action: 'filters' | 'discover', input: object = {}) {
    const n = ++request.current
    lock(true)
    problem('')
    try {
      const data = await api.post<Discovery>(path + '/' + action, input)
      if (n !== request.current) return
      set(data)
      cache.setQueryData<Catalog>([path], (prior) => prior && { ...prior, github: data })
    } catch (e) {
      if (n === request.current) problem(err(e))
    } finally {
      if (n === request.current) lock(false)
    }
  }
  const refresh = initial?.online && initial.settings.enabled
  useEffect(() => {
    if (refresh) void sync('discover')
    return () => {
      request.current++
    }
  }, [path, refresh])
  return { recommendations: current || initial, error, busy, sync }
}

function Preview({
  current,
  previous,
  rollback,
  w,
  pending,
  install,
}: {
  current: Release
  previous?: Release
  rollback: boolean
  w: string
  pending: boolean
  install: () => void
}) {
  const [allowed, consent] = useState(false)
  const same = current.digest === previous?.digest
  const added = current.requires.filter((t) => !previous?.requires.includes(t))
  const changed =
    previous &&
    [...new Set([...current.files, ...previous.files])].filter((f) => current.texts[f] !== previous.texts[f])
  return (
    <div className="market-detail skill-preview">
      <div className="market-heading">
        {current.source === 'github' ? <Github /> : <BookmarkPlus />}
        <h3>{current.title}</h3>
        <span>{short(current.version)}</span>
      </div>
      <p>{current.result}</p>
      <p>
        <b>{tr('来源')}</b>　{current.repo || tr('本项目')}
        {current.folder && ' / ' + current.folder}　·　{current.author}　·　{current.license}
      </p>
      {current.location && (
        <p className="hint">
          {tr('仓库地址')}　{current.location}
        </p>
      )}
      {Object.entries(current.licenseFiles || {}).map(([name, body]) => (
        <details key={name}>
          <summary>{tr('方法授权与署名 · {name}').replace('{name}', name)}</summary>
          <pre>{body}</pre>
        </details>
      ))}
      {previous && previous.license !== current.license && (
        <p>
          {tr('许可变更')}　{previous.license} → {current.license}
        </p>
      )}
      <p>
        <b>{tr('工具依赖')}</b>　{names(current.requires)}
      </p>
      <p className="hint">
        {tr(
          '仅供指定成员的正式研究阶段使用。外部查询须预览，每次写入都需确认。方法和参考资料会占用上下文，工具往返可能增加请求。',
        )}
      </p>
      {previous && !same && (
        <div className="market-sample">
          <b>{tr('与当前版本 {version} 对照').replace('{version}', short(previous.version))}</b>
          <p>
            {tr('变更文件')}　{changed?.join(tr('、')) || tr('文件内容相同')}
          </p>
          <p>
            {tr('新增权限')}　{added.length ? names(added) : tr('无')}
          </p>
          <p>{tr('已批准研究继续使用原版本。更新后，新研究需按新版核对工具绑定。')}</p>
        </div>
      )}
      {current.files.map((file) => (
        <details key={file} open={file === 'SKILL.md'}>
          <summary>
            {file} · {tr('{count} 字符').replace('{count}', current.texts[file].length.toLocaleString())}
          </summary>
          {previous && changed?.includes(file) && previous.texts[file] && (
            <>
              <b>{tr('当前')}</b>
              <pre>{previous.texts[file]}</pre>
              <b>{tr('候选')}</b>
            </>
          )}
          <pre>{current.texts[file]}</pre>
        </details>
      ))}
      <details>
        <summary>{tr('来源版本与内容摘要')}</summary>
        <p className="hint">{current.version}</p>
        <p className="hint">SHA-256 · {current.digest}</p>
      </details>
      {current.blocked.length ? (
        <div role="alert" className="market-sample">
          <b>{tr('暂不可安装')}</b>
          {current.blocked.map((v, i) => (
            <p key={i}>{v}</p>
          ))}
          {current.findings.map((v, i) => (
            <small key={i}>{v}　</small>
          ))}
        </div>
      ) : (
        <>
          <p>
            <ShieldCheck size={16} /> {tr('文字检查通过。请核对指令、依赖、许可和适用范围。')}
          </p>
          {!!current.requires.length && (
            <ToolBindings w={w} skillId={current.id} digest={current.digest} requires={current.requires} />
          )}
          {same ? (
            <p className="market-sample">{tr('与本项目当前版本一致。')}</p>
          ) : (
            <>
              <label className="market-selector">
                <input type="checkbox" checked={allowed} onChange={(e) => consent(e.target.checked)} />
                {tr('我已核对来源、内容、许可和工具权限，允许在本项目中使用。')}
              </label>
              <button className="primary" disabled={pending || !allowed} onClick={install}>
                {rollback ? tr('确认回退') : previous ? tr('确认更新') : tr('确认安装到本项目')}
              </button>
              {!previous && (
                <p className="hint">{tr('首次安装后需另行启用。安装或绑定不会自动开始研究。')}</p>
              )}
            </>
          )}
        </>
      )}
    </div>
  )
}

export function SkillDiscovery({
  w,
  path,
  data,
  tab,
  tabLabel,
  installed,
  onSelect,
  feed,
}: Props & { feed: ReturnType<typeof useRecommendations> }) {
  const { recommendations: rec, error, busy, sync } = feed
  const [query, search] = useState('')
  const [category, pickCategory] = useState('')
  const [res, set] = useState<Discovery>()
  const [entries, choices] = useState<Entry[]>()
  const [form, edit] = useState<Build>(blank)
  const [current, setPreview] = useState<Release>()
  const [previous, compare] = useState<Release>()
  const [pending, lock] = useState(false)
  const [notice, problem] = useState('')
  const [interests, interest] = useState(rec?.settings.interests.join('、') || '')
  const seq = useRef(0)
  const term = query.trim()
  const local = tab === 'personal'
  const home = tab === 'discover'
  const online = !!rec?.online
  const loaded = installed ? data.catalog.find((c) => c.id === installed) : null
  const prefs = rec?.settings
  function filters(change: Partial<Settings>) {
    if (prefs) void sync('filters', { ...prefs, ...change })
  }
  async function lookup(remote: boolean) {
    const id = ++seq.current
    problem('')
    lock(remote)
    try {
      const v = await api.post<Discovery>(path + '/search', { query: term, online: remote })
      if (seq.current === id) set(v)
    } catch (e) {
      if (id === seq.current) problem(err(e))
    } finally {
      if (id === seq.current) lock(false)
    }
  }
  useEffect(() => {
    if (tab !== 'github' || installed) return
    const ticket = seq.current
    const timer = setTimeout(() => {
      if (ticket === seq.current) void lookup(false)
    }, 180)
    return () => {
      clearTimeout(timer)
      seq.current++
    }
  }, [term, tab, installed, path])
  async function inspect(body: PreviewRequest) {
    const id = ++seq.current
    lock(true)
    problem('')
    try {
      const v = await api.post<Release | { choices: Entry[] }>(path + '/preview', body)
      if (id !== seq.current) return
      if ('choices' in v) {
        choices(v.choices)
        return
      }
      const item = data.installed[v.id]
      const prev = item
        ? item.version === v.version
          ? v
          : await api.post<Release>(path + '/preview', { id: v.id, version: item.version })
        : undefined
      if (seq.current !== id) return
      compare(prev)
      setPreview(v)
    } catch (e) {
      if (id === seq.current) problem(err(e))
    } finally {
      if (id === seq.current) lock(false)
    }
  }
  const rollback = !!current && current.version === data.installed[current.id]?.previous
  async function install() {
    if (!current || pending) return
    lock(true)
    problem('')
    try {
      const v = await api.post<Catalog>(path + '/install', {
        id: current.id,
        revision: data.revision,
        action: rollback ? 'rollback' : previous ? 'update' : 'install',
        reviewed: true,
        version: current.version,
        digest: current.digest,
      })
      cache.setQueryData([path], v)
      setPreview(undefined)
      onSelect(current.id)
    } catch (e) {
      problem(err(e))
      void cache.invalidateQueries({ queryKey: [path] })
    } finally {
      lock(false)
    }
  }
  const results = entries || (!home && res ? res.entries : rec?.entries) || []
  const categories = [...new Set(results.map((e) => e.category))]
  const list =
    !home && !entries && categories.includes(category)
      ? results.filter((e) => e.category === category)
      : results
  const warning = (!home && res ? res.warning : rec?.warning) || error
  const retry = res?.retryAt || rec?.retryAt
  return (
    <section className="skill-discovery" aria-label={tr('社区研究技能')}>
      {current ? (
        <>
          <button
            className="text-btn"
            onClick={() => {
              setPreview(undefined)
              problem('')
            }}
            disabled={pending}
          >
            {tr('‹ 返回{target}').replace('{target}', loaded ? tr('已安装方法') : tabLabel)}
          </button>
          <Preview
            current={current}
            previous={previous}
            rollback={rollback}
            pending={pending}
            w={w}
            install={install}
            key={current.digest}
          />
        </>
      ) : loaded ? (
        <div className="market-buttons">
          <button
            className="secondary"
            onClick={() => void inspect({ id: loaded.id, version: data.installed[loaded.id].version })}
          >
            {tr('查看已安装内容')}
          </button>
          {data.installed[loaded.id].previous && (
            <button
              className="secondary"
              disabled={pending}
              onClick={() => void inspect({ id: loaded.id, version: data.installed[loaded.id].previous! })}
            >
              {tr('核对回退版本')}
            </button>
          )}
          {loaded.location && (
            <button
              className="secondary"
              disabled={!online || pending}
              onClick={() => void inspect({ location: loaded.location! })}
            >
              {tr('检查 GitHub 更新')}
            </button>
          )}
        </div>
      ) : local ? (
        <Composer
          w={w}
          form={form}
          edit={edit}
          submit={() => void inspect({ ...form, source: 'personal' })}
        />
      ) : (
        <>
          {!home && (
            <>
              <form
                className="skill-search"
                onSubmit={(e) => {
                  e.preventDefault()
                  if (!pending && term) void lookup(online)
                }}
              >
                <div className="search">
                  <Search size={18} />
                  <input
                    type="search"
                    aria-label={tr('搜索 GitHub 技能')}
                    maxLength={220}
                    placeholder={tr('搜索方法、学科，或粘贴 GitHub 链接')}
                    value={query}
                    onChange={(e) => {
                      search(e.target.value)
                      choices(undefined)
                      set(undefined)
                      seq.current++
                      lock(false)
                    }}
                  />
                </div>
                <button type="submit" className="primary" disabled={!term || pending}>
                  {online ? tr('搜索 GitHub') : tr('搜索本机')}
                </button>
                <button
                  type="button"
                  className="secondary"
                  disabled={!online || pending || !term}
                  onClick={() => void inspect({ location: term })}
                >
                  {tr('检查链接')}
                </button>
              </form>
              <p className="hint">
                {online
                  ? tr('输入时只查本机。提交搜索会将输入的关键词发给 GitHub，检查链接只读取指定公开仓库。')
                  : tr('本项目仅查本机目录和已缓存版本。')}
              </p>
              {res?.remoteCount !== undefined && (
                <small>
                  {tr('GitHub 返回 {count} 项 · 已合并本机命中').replace('{count}', String(res.remoteCount))}
                </small>
              )}
              <details>
                <summary>{tr('推荐与偏好')}</summary>
                <label className="market-selector">
                  <input
                    type="checkbox"
                    checked={!!prefs?.enabled}
                    disabled={busy}
                    onChange={(e) => filters({ enabled: e.target.checked })}
                  />
                  {tr('打开市场时刷新公共推荐（每天最多一次）')}
                </label>
                <label>
                  {tr('优先学科和方法')}
                  <input
                    placeholder={tr('例如，历史、质性研究')}
                    value={interests}
                    onChange={(e) => interest(e.target.value)}
                  />
                </label>
                <div className="market-buttons">
                  <button
                    className="secondary"
                    disabled={busy}
                    onClick={() =>
                      filters({
                        interests: interests
                          .split(/[、,，]/)
                          .map((x) => x.trim())
                          .filter(Boolean),
                      })
                    }
                  >
                    {tr('保存偏好')}
                  </button>
                  {!!prefs?.hidden.length && (
                    <button className="text-btn" disabled={busy} onClick={() => filters({ hidden: [] })}>
                      {tr('恢复已隐藏的 {count} 项').replace('{count}', String(prefs.hidden.length))}
                    </button>
                  )}
                  {online && prefs?.enabled && (
                    <button
                      className="text-btn"
                      disabled={busy}
                      onClick={() => void sync('discover', { refresh: true })}
                    >
                      {tr('立即刷新公共目录')}
                    </button>
                  )}
                </div>
              </details>
            </>
          )}
          {(!home || prefs?.enabled) && (
            <div className="market-heading">
              <Github />
              <h3>
                {entries ? tr('选择仓库内的技能') : home ? tr('人文社科 · GitHub 推荐') : tr('公开技能目录')}
              </h3>
              <small>
                {busy
                  ? tr('正在更新推荐…')
                  : rec?.refreshed
                    ? tr('上次更新 {time}').replace('{time}', new Date(rec.refreshed).toLocaleString())
                    : tr('随应用附带的索引')}
              </small>
            </div>
          )}
          {!home && !entries && categories.length > 1 && (
            <div className="market-buttons">
              <select
                aria-label={tr('技能学科')}
                value={categories.includes(category) ? category : ''}
                onChange={(e) => pickCategory(e.target.value)}
              >
                <option value="">{tr('全部学科')}</option>
                {categories.map((v) => (
                  <option key={v}>{v}</option>
                ))}
              </select>
            </div>
          )}
          {!!warning && (
            <small>
              {warning}{' '}
              {retry
                ? tr('可在 {time} 后重试。').replace('{time}', new Date(retry).toLocaleTimeString())
                : ''}
            </small>
          )}
          {entries && (
            <button className="text-btn" onClick={() => choices(undefined)}>
              {tr('返回搜索结果')}
            </button>
          )}
          <div className="market-grid">
            {list.map((v) => (
              <article key={v.id} className="market-card">
                <small>
                  {v.category} ·{' '}
                  {v.license
                    ? tr(v.cached ? '方法许可 {license}' : '仓库标记 {license}').replace(
                        '{license}',
                        v.license,
                      )
                    : tr('许可待核')}{' '}
                  {v.stars != null ? ' · ★ ' + v.stars : ''}
                </small>
                <b>{v.title}</b>
                <p>{v.result}</p>
                <small>
                  {v.repo}
                  {v.folder && '/' + v.folder}
                </small>
                <div className="market-buttons">
                  {online && (
                    <button
                      className="text-btn"
                      disabled={pending}
                      onClick={() => void inspect({ location: v.location })}
                    >
                      {tr('查看方法与依赖')} <ChevronRight size={14} />
                    </button>
                  )}
                  {v.cached && (
                    <button
                      className="text-btn"
                      disabled={pending}
                      onClick={() => void inspect({ id: v.id, version: v.cached! })}
                    >
                      {tr('本机预览')} {short(v.cached)}
                    </button>
                  )}
                  {!online && !v.cached && <small>{tr('离线 · 仅有目录说明')}</small>}
                </div>
                {home && (
                  <details>
                    <summary>{tr('减少此类推荐')}</summary>
                    <div className="market-buttons">
                      {[
                        { key: v.id, label: tr('此方法') },
                        { key: v.repo, label: tr('该仓库') },
                        { key: v.repo.split('/')[0], label: tr('该作者') },
                      ].map(({ key, label }) => (
                        <button
                          key={key}
                          className="text-btn"
                          disabled={busy}
                          onClick={() => filters({ hidden: [...new Set([...(prefs?.hidden || []), key])] })}
                        >
                          {tr('隐藏')}
                          {label}
                        </button>
                      ))}
                    </div>
                  </details>
                )}
              </article>
            ))}
          </div>
          {!home && res && !list.length && !pending && (
            <p className="hint">{tr('未找到匹配项，可尝试中文别名、英文关键词或仓库目录链接。')}</p>
          )}
        </>
      )}
      {pending && <p role="status">{tr('正在核对版本和依赖…')}</p>}
      {!!notice && <p role="alert">{notice}</p>}
    </section>
  )
}

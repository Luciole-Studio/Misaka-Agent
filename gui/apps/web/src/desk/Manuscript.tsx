import { tr } from '../locale'
import { ZoteroManuscript } from '../ToolBindings'
import { useEffect, useState } from 'react'
import { BookOpen, Check, Download, FilePenLine, Plus, Save } from 'lucide-react'
import { RichText } from '../RichText'
import { anchorOf, CheckForm, EvidenceList, IssueList } from './Evidence'
import { Proposals } from './Proposals'
import { useCopies, useCopy, VersionChanges } from './Copies'
import { grants, type Evidence, relations, type Draft, type DeskRun } from './service'
import type { RunProps } from './RunPage'

type Editing = { input: Draft; previous: DeskRun['draft'] }
function signature(draft?: Draft | null) {
  if (!draft) return ''
  return JSON.stringify([
    draft.version,
    draft.body,
    draft.review ?? '',
    draft.checks ?? [],
    draft.issueChecks ?? [],
  ])
}

export function Manuscript({
  run,
  initialVersion,
  actions,
  notice,
  read,
  reread,
  sourcePack,
  onExport,
}: RunProps) {
  const copies = useCopies()
  // A selection belongs to this view. Reopening prefers the adopted edition,
  // while edits and explicit links keep their own version.
  const [selected, select] = useState<number | undefined>(initialVersion)
  const [editing, edit] = useCopy<Editing | undefined>('writing:' + run.id, undefined)
  const [quick, focusCheck] = useState<Evidence>()
  const [checking, check] = useState(false)
  const [confirm, ask] = useState<'cancel' | 'discard'>()
  const [discarding, setDiscarding] = useState<DeskRun['draft']>()
  const latest = run.versions.at(-1)!
  const saved = Object.keys(copies.rows)
    .filter(
      (key) =>
        key.startsWith('saved:writing:' + run.id + ':') || key.startsWith('fork:writing:' + run.id + ':'),
    )
    .flatMap((key) => {
      const value = copies.get<Editing | undefined>(key, undefined)
      return value?.input && typeof value.input.body === 'string' && Number.isInteger(value.input.version)
        ? [{ key, draft: value.input }]
        : []
    })
  useEffect(() => {
    if (initialVersion !== undefined && !editing && run.versions.some((v) => v.number === initialVersion))
      select(initialVersion)
  }, [initialVersion])
  const current =
    run.versions.find((v) => v.number === (editing?.input.version ?? selected ?? run.adopted)) ?? latest
  const previous = run.versions[run.versions.indexOf(current) - 1]
  const { number: version, body } = current
  const sources = current.sources ?? (version === latest.number ? run.sources : [])
  const pending = current.pending ?? (version === latest.number ? run.pending : [])
  const issues = current.issues?.length
    ? current.issues
    : current.issueChecks?.length
      ? current.issueChecks
      : (current.issues ?? (version === latest.number ? run.issues : []))
  const canAdopt =
    (run.status === 'done' || run.status === 'limited') &&
    !!body.trim() &&
    !((run.incompleteFirst ?? run.partial) && version === 1) &&
    (!run.planVersion || !!current.paragraphs?.length)
  const adopted = run.adopted === version
  const input = editing?.input
  const conflict =
    editing &&
    (input?.version !== latest.number ||
      editing.previous?.id !== run.draft?.id ||
      signature(editing.previous) !== signature(run.draft))
  const canSave =
    !actions.busy &&
    !conflict &&
    !checking &&
    !!input?.body.trim() &&
    !input.issueChecks?.some((c) => !c.reason.trim())
  const changed =
    input &&
    (input.body !== latest.body || input.review?.trim() || input.issueChecks?.length || input.checks?.length)
  const dirty = editing && (editing.previous ? signature(editing.previous) !== signature(input) : !!changed)
  function update(fields: Partial<Draft>) {
    if (editing) edit({ ...editing, input: { ...editing.input, ...fields } })
    ask(undefined)
  }
  function finish() {
    edit(undefined)
    check(false)
    ask(undefined)
  }
  function begin(draft?: Draft) {
    select(draft?.version ?? version)
    edit({ input: draft ?? { version: latest.number, body }, previous: run.draft })
    ask(undefined)
  }
  async function save(action: 'draft' | 'revise') {
    if (!input || !canSave) return
    const result = await actions.send({
      action,
      runId: run.id,
      version: input.version,
      body: input.body,
      ...(editing?.previous?.id ? { draftId: editing.previous.id } : {}),
      ...(input.review?.trim() ? { review: input.review.trim() } : {}),
      ...(input.checks?.length ? { checks: input.checks } : {}),
      ...(input.issueChecks?.length ? { issueChecks: input.issueChecks } : {}),
    })
    const next = result?.runs.find((r) => r.id === run.id)
    if (!next) return
    if (action === 'draft') {
      if (next.draft) edit({ input: next.draft, previous: next.draft })
      notice(tr('草稿已存入本机项目。已采用的版本保持不变。'))
      ask(undefined)
    } else {
      select(next.versions.at(-1)?.number)
      finish()
    }
  }
  async function returnToNote() {
    const result = await actions.send({ action: 'reread', runId: run.id, version })
    const note =
      result?.notes.find((n) => n.runId === run.id && n.runVersion === version) ??
      result?.notes.find((n) => n.runId === run.id && n.runVersion == null)
    if (note) reread(note)
  }
  function locate(sid: string, page: number) {
    const matches = sources.filter((s) => s.page === page && (s.sourceId ?? run.sourceId) === sid)
    if (!matches.length) {
      notice(tr('此页未列入本次依据，请先核对引用。'), true)
      return
    }
    const anchor = anchorOf(matches[0])
    if (
      anchor &&
      matches.every((s) => s.start === anchor.start && s.end === anchor.end && s.quote === anchor.quote)
    )
      run.materials?.length ? read(page, anchor, sid) : read(page, anchor)
    else {
      run.materials?.length ? read(page, undefined, sid) : read(page)
      if (matches.length > 1) notice(tr('这页有多条依据，可在“本轮依据”中逐句定位。'))
    }
  }
  return (
    <section className="desk-manuscript desk-rule" aria-label={tr('正文与依据')}>
      <div className="desk-line">
        <h3>{tr('正文与依据')}</h3>
        <div className="grow" />
        {run.adopted != null && (
          <span className="desk-caption">
            {tr('已采用第 {version} 版').replace('{version}', String(run.adopted))}
          </span>
        )}
        <select
          aria-label={tr('稿件版本')}
          value={version}
          disabled={!!input || actions.busy}
          onChange={(e) => {
            select(+e.target.value)
            ask(undefined)
          }}
        >
          {run.versions.map((v) => (
            <option key={v.number} value={v.number}>
              {tr('第 {version} 版 · {by}').replace('{version}', String(v.number)).replace('{by}', v.by)}
            </option>
          ))}
        </select>
      </div>
      {editing && initialVersion && initialVersion !== version && (
        <details className="desk-caution">
          <summary>
            {tr('你正在编辑第 {version} 版。展开对照重读来源第 {initialVersion} 版')
              .replace('{version}', String(version))
              .replace('{initialVersion}', String(initialVersion))}
          </summary>
          <div style={{ whiteSpace: 'pre-wrap' }}>
            {run.versions.find((v) => v.number === initialVersion)?.body}
          </div>
        </details>
      )}
      {current.review && (
        <p className="desk-caption">{tr('本版作者核对说明 {review}').replace('{review}', current.review)}</p>
      )}
      {input ? (
        <fieldset disabled={actions.busy} className="desk-editor">
          <div className="desk-line">
            <b>{tr('底稿 · 第 {version} 版').replace('{version}', String(version))}</b>
            <span className="desk-caption">
              {dirty
                ? tr('正在本机暂存，尚未保存为正式版本。')
                : editing?.previous
                  ? tr('本机草稿已保存')
                  : tr('保留原稿，修改后另存新版。')}
            </span>
          </div>
          {version !== input.version && (
            <p className="desk-caution">
              {tr('正在以旧稿为起点。保存后将追加在第 {version} 版之后，请确认保留新版改动。').replace(
                '{version}',
                String(input.version),
              )}
            </p>
          )}
          <textarea
            aria-label={tr('稿件正文')}
            rows={12}
            value={input.body}
            maxLength={120000}
            autoFocus
            onChange={(e) => update({ body: e.target.value })}
          />
          <p className="desk-caption">
            {tr('空行分段。引文 [1:3] 对应材料 1 的第 3 页。改动判断后需重新核对依据。')}
          </p>
          <IssueList
            key={version}
            items={issues}
            read={read}
            checks={input.issueChecks}
            change={version === input.version ? (issueChecks) => update({ issueChecks }) : undefined}
          />
          {(!current.paragraphs || !!input.review) && (
            <label className="desk-field">
              {tr('作者核对说明')}
              <textarea
                rows={2}
                maxLength={4000}
                value={input.review ?? ''}
                placeholder={tr('填写核查经过。仅一项待核问题时将作为修订理由。')}
                onChange={(e) => update({ review: e.target.value })}
              />
            </label>
          )}
          {version === input.version && !!current.paragraphs?.length && (
            <div className="desk-rule">
              <h3>{tr('原句核对')}</h3>
              <p className="desk-caption">
                {tr('可一次添加多条支持或反驳同一段的原句。保存新版本时逐条核对位置。')}
              </p>
              {input.checks?.map((c, i) => (
                <div key={i} className="desk-line desk-issue">
                  <div>
                    <b>
                      {tr('第 {paragraph} 段 · 第 {page} 页 · {relation}')
                        .replace(
                          '{paragraph}',
                          String(current.paragraphs!.findIndex((p) => p.id === c.paragraphId) + 1),
                        )
                        .replace('{page}', String(c.page))
                        .replace('{relation}', tr(relations[c.relation]))}
                    </b>
                    <p>{c.quote}</p>
                    <p className="desk-caption">{c.reason}</p>
                  </div>
                  <button
                    className="text-btn"
                    onClick={() => update({ checks: input.checks?.filter((_, j) => j !== i) })}
                  >
                    {tr('移除此条')}
                  </button>
                </div>
              ))}
              {checking ? (
                <CheckForm
                  run={run}
                  edition={current}
                  sources={sources}
                  read={read}
                  cancel={() => check(false)}
                  save={(value) => {
                    update({ checks: [...(input.checks ?? []), value] })
                    check(false)
                  }}
                />
              ) : (
                <button
                  className="text-btn"
                  disabled={(input.checks?.length ?? 0) >= 500}
                  onClick={() => check(true)}
                >
                  <Plus />
                  {tr('添加原句核对')}
                </button>
              )}
            </div>
          )}
          {conflict && (
            <div role="alert" className="desk-warning">
              <p className="desk-caution">
                {tr('已有新稿或其他窗口改动了草稿。请核对差异，再以最新版本为底稿继续修改。')}
              </p>
              <VersionChanges before={run.draft?.body ?? latest.body} after={input.body} conflict />
              <details>
                <summary>{tr('对照最新内容')}</summary>
                <p className="desk-quote">{run.draft?.body ?? latest.body}</p>
              </details>
              <button
                className="secondary"
                onClick={() => {
                  copies.put('fork:writing:' + run.id + ':' + crypto.randomUUID(), editing)
                  select(latest.number)
                  edit({ previous: run.draft, input: { version: latest.number, body: input.body } })
                  check(false)
                  ask(undefined)
                }}
              >
                {tr('保留副本，以最新版本核对本窗正文')}
              </button>
            </div>
          )}
          {confirm === 'cancel' ? (
            <div className="desk-line desk-actions">
              <span className="desk-caution">{tr('放弃此次未保存的修改？')}</span>
              <button className="secondary" onClick={() => ask(undefined)}>
                {tr('继续编辑')}
              </button>
              <button className="secondary" onClick={finish}>
                {tr('放弃修改')}
              </button>
            </div>
          ) : (
            <div className="desk-line desk-actions">
              <button className="secondary" onClick={() => (dirty || checking ? ask('cancel') : finish())}>
                {dirty ? tr('取消编辑') : tr('退出编辑')}
              </button>
              <div className="grow" />
              <button className="secondary" disabled={!canSave || !dirty} onClick={() => save('draft')}>
                <Save />
                {tr('保存草稿')}
              </button>
              <button className="primary" disabled={!canSave || !changed} onClick={() => save('revise')}>
                {tr('保存新版本')}
              </button>
            </div>
          )}
        </fieldset>
      ) : (
        <>
          {saved.length > 0 && (
            <details className="desk-subform">
              <summary>{tr('冲突副本 · {count} 份').replace('{count}', String(saved.length))}</summary>
              <p>{tr('取回后只把正文放入编辑器，不继承旧稿的核对意见。当前正式版本不会改变。')}</p>
              {saved.map(({ key, draft }, i) => (
                <details key={key}>
                  <summary>
                    {tr('副本 {index} · 基于第 {version} 版 · {excerpt}')
                      .replace('{index}', String(i + 1))
                      .replace('{version}', String(draft.version))
                      .replace('{excerpt}', draft.body.slice(0, 36))}
                  </summary>
                  <p className="desk-quote">{draft.body}</p>
                  {draft.review && <p>{draft.review}</p>}
                  {draft.issueChecks?.map((c) => (
                    <p key={c.index}>
                      {tr('第 {index} 项 · {reason}')
                        .replace('{index}', String(c.index))
                        .replace('{reason}', c.reason)}
                    </p>
                  ))}
                  {draft.checks?.map((c, n) => (
                    <p key={n}>
                      {c.quote} · {c.reason}
                    </p>
                  ))}
                  <VersionChanges before={latest.body} after={draft.body} conflict />
                  <button
                    className="secondary"
                    onClick={() => begin({ version: latest.number, body: draft.body })}
                  >
                    {tr('取回副本 {index} 的正文').replace('{index}', String(i + 1))}
                  </button>
                </details>
              ))}
            </details>
          )}
          {run.draft && (
            <fieldset className="desk-subform" disabled={actions.busy}>
              <div className="desk-line">
                <b>
                  {tr('有一份本机草稿 · 基于第 {version} 版').replace('{version}', String(run.draft.version))}
                </b>
                <button className="text-btn" onClick={() => begin(run.draft!)}>
                  {tr('继续编辑草稿')}
                </button>
              </div>
              <details>
                <summary>{tr('预览草稿')}</summary>
                <p className="desk-quote">{run.draft.body}</p>
              </details>
              {confirm === 'discard' &&
              discarding?.id === run.draft.id &&
              signature(discarding) === signature(run.draft) ? (
                <div className="desk-line">
                  <span className="desk-caution">{tr('删除后无法恢复这份草稿。')}</span>
                  <button className="text-btn" onClick={() => ask(undefined)}>
                    {tr('保留草稿')}
                  </button>
                  <button
                    className="secondary"
                    onClick={async () => {
                      if (
                        await actions.send({
                          action: 'discardDraft',
                          runId: run.id,
                          version: latest.number,
                          ...(discarding?.id ? { draftId: discarding.id } : {}),
                        })
                      )
                        ask(undefined)
                    }}
                  >
                    {tr('确认删除草稿')}
                  </button>
                </div>
              ) : (
                <button
                  className="text-btn"
                  onClick={() => {
                    setDiscarding(run.draft)
                    ask('discard')
                  }}
                >
                  {tr('删除草稿')}
                </button>
              )}
            </fieldset>
          )}
          <div className="desk-reading-edition">
            <RichText text={body} sources={grants(run).map((g) => g.sourceId)} onRead={locate} />
            {!!pending.length && (
              <aside className="desk-review-aside" aria-label={tr('本版待核对')}>
                <div className="desk-caution desk-warning">
                  <strong>{adopted ? tr('已采用的版本需要复核') : tr('本版待核对')}</strong>
                  {pending.map((item, i) => (
                    <p key={i}>{item}</p>
                  ))}
                </div>
                {version === latest.number && !run.draft && !!current.paragraphs?.length && (
                  <section className="quick-check">
                    {current.paragraphs
                      .filter((p) => p.pending?.length)
                      .map((p) => {
                        const refs = sources.filter((r) => r.paragraphId === p.id)
                        return (
                          <article key={p.id}>
                            <b>{p.text}</b>
                            {refs.map((s, i) => (
                              <div key={i} className="desk-line">
                                <button
                                  className="text-btn"
                                  onClick={() => read(s.page, anchorOf(s), s.sourceId)}
                                >
                                  {tr('{label} · 第 {page} 页')
                                    .replace('{label}', s.label)
                                    .replace('{page}', String(s.page))}
                                </button>
                                <span className="grow">{s.quote}</span>
                                <button
                                  className="secondary"
                                  disabled={actions.busy}
                                  onClick={() => focusCheck(s)}
                                >
                                  {tr('核对这句')}
                                </button>
                              </div>
                            ))}
                            {quick?.paragraphId === p.id && sources.includes(quick) && (
                              <fieldset disabled={actions.busy}>
                                <p>
                                  {tr('对照上下文后选择关系。记入时自动保存新版本，仍由你决定是否采用。')}
                                </p>
                                <CheckForm
                                  key={sources.indexOf(quick)}
                                  run={run}
                                  edition={current}
                                  sources={sources}
                                  read={read}
                                  initial={quick}
                                  cancel={() => focusCheck(undefined)}
                                  save={async (value) => {
                                    const result = await actions.send({
                                      action: 'revise',
                                      runId: run.id,
                                      version,
                                      body,
                                      checks: [value],
                                    })
                                    const updated = result?.runs.find((r) => r.id === run.id)
                                    if (updated) {
                                      select(updated.versions.at(-1)?.number)
                                      focusCheck(undefined)
                                      notice(tr('已保存核对意见与新版本。'))
                                    }
                                  }}
                                />
                              </fieldset>
                            )}
                          </article>
                        )
                      })}
                  </section>
                )}
              </aside>
            )}
          </div>
          {previous && <VersionChanges before={previous.body} after={body} />}
          <fieldset className="desk-line" disabled={actions.busy}>
            {!run.draft && (
              <button className="secondary" onClick={() => begin()}>
                <FilePenLine />
                {version === latest.number ? tr('编辑正文') : tr('以此版为底稿')}
              </button>
            )}
            {!!sources.length && (
              <button className="secondary" onClick={returnToNote}>
                <BookOpen />
                {tr('带回重读')}
              </button>
            )}
            <div className="grow" />
            <button
              className="secondary"
              onClick={async () => {
                if (await actions.exportWord(run.id, version)) onExport?.()
              }}
            >
              <Download />
              {tr('导出 Word')}
            </button>
            {sourcePack && (
              <button
                type="button"
                className="secondary"
                title={tr('包括当前版本的 Word、正文、核对记录及引用原句，不含完整材料。')}
                onClick={() => void actions.exportWord(run.id, version, true)}
              >
                {tr('导出来源包')}
              </button>
            )}
            {canAdopt && !adopted && (
              <button
                className="primary"
                onClick={() => actions.send({ action: 'adopt', runId: run.id, version })}
              >
                <Check />
                {tr('采用此版')}
              </button>
            )}
          </fieldset>
          <p className="desk-caption">
            {tr('重读和 Word 副本均使用第 {version} 版，不含草稿。').replace('{version}', String(version))}
            {canAdopt ? ' ' + tr('采用与证据核实分别记录。') : ' ' + tr('此版正文还未完成。')}
          </p>
          {sourcePack && !run.practice && run.workspaceId && (
            <ZoteroManuscript run={run} version={version} body={body} pending={pending} />
          )}
          <IssueList key={version} items={issues} read={read} />
        </>
      )}
      <EvidenceList key={version} run={run} edition={current} sources={sources} read={read} />
      {!input && !run.goalId && <Proposals edition={current} run={run} actions={actions} select={select} />}
    </section>
  )
}

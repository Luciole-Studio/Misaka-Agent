import { tr } from '../locale'
import { Assignments } from './Assignments'
import { ResearchTool, toolName } from '../ToolBindings'
import { generationStages, profileText } from '../GenerationControls'
import { useState } from 'react'
import { LoaderCircle, Play, Square } from 'lucide-react'
import { Inquiries, Progress, Records, progress } from './Records'
import { IssueList } from './Evidence'
import { Manuscript } from './Manuscript'
import { NativeUsage, UsageDetails } from '../StudyUsage'
import { Alert } from '../Panels'
import {
  grants,
  allowed,
  deskError,
  excerpt,
  pageList,
  statuses,
  type DeskActions,
  type DeskRun,
  type PrivateNote,
} from './service'
import type { Notify, TextAnchor } from '../api'

export type RunProps = {
  run: DeskRun
  initialVersion?: number
  name: string
  actions: DeskActions
  notice: Notify
  read: (page: number, anchor?: TextAnchor, source?: string) => void
  editPlan?: () => void
  deepen?: () => void
  sourcePack?: boolean
  expandable?: boolean
  warnRemaining?: number
  onExport?: () => void
  openStudy?: (id: string) => void
  openGoal?: (id: string) => void
  openRun?: (id: string) => void
  reread: (note: PrivateNote) => void
}

function Brief({
  run,
  name,
  onRemoveReading,
}: Pick<RunProps, 'run' | 'name'> & { onRemoveReading?: (index: number | 'all') => void }) {
  const isNative = run.driver === 'native' || run.engine === 'native'
  const stageNames: Record<string, string> = generationStages()
  return (
    <div className="desk-brief">
      <dl>
        <dt>{tr('研究编号')}</dt>
        <dd>
          {run.nativeRunId || run.id}
          {run.planVersion && (
            <small className="desk-caption">
              {' '}
              {tr('· 计划第 {version} 版').replace('{version}', String(run.planVersion))}
            </small>
          )}
        </dd>
        {isNative && (
          <>
            <dt>{tr('调度引擎')}</dt>
            <dd className={run.driver === 'native' ? undefined : 'desk-caution'}>
              {run.driver === 'native'
                ? tr('原生调度')
                : tr('未确认原生调度（当前返回：{driver}）').replace('{driver}', run.driver || tr('未提供'))}
            </dd>
            <dt>{tr('审批策略')}</dt>
            <dd className={typeof run.planApproval === 'boolean' ? undefined : 'desk-caution'}>
              {typeof run.planApproval === 'boolean'
                ? run.planApproval === false
                  ? tr('范围内自动执行')
                  : tr('每步手动审批')
                : tr('未确认审批策略')}
            </dd>
          </>
        )}
        {run.method && (
          <>
            <dt>{tr('研究方法')}</dt>
            <dd>
              {run.method.title ?? run.method.id} · {run.method.version} · {run.method.role}
            </dd>
          </>
        )}
        {grants(run).length > 1 ? (
          <>
            <dt>{tr('材料与授权')}</dt>
            <dd>
              {grants(run).map((g, i) => (
                <p key={g.sourceId}>
                  {tr('材料')} {i + 1} · {g.name} · {pageList(g.ranges)} ·{' '}
                  {tr('来源版 {version}').replace('{version}', g.sourceVersion?.slice(0, 8) ?? '')}
                </p>
              ))}
              {tr('普通取证先取每份前四个授权页，实际输入见调用记录。')}
            </dd>
          </>
        ) : (
          <>
            <dt>{tr('材料')}</dt>
            <dd>
              {name}
              {run.sourceVersion && (
                <small className="desk-caption" title={run.sourceVersion}>
                  {' '}
                  {tr('· 来源版 {version}').replace('{version}', run.sourceVersion.slice(0, 8))}
                </small>
              )}
            </dd>
            <dt>{tr('允许查阅')}</dt>
            <dd>
              {pageList(allowed(run))} ·{' '}
              {tr('共 {count} 页').replace(
                '{count}',
                String(allowed(run).reduce((n, r) => n + r.last - r.first + 1, 0)),
              )}
            </dd>
            <dt>{tr('首次选入')}</dt>
            <dd>
              {tr('{excerpt}。总管可查阅全部授权页的文字或选段。').replace(
                '{excerpt}',
                excerpt(allowed(run)),
              )}
            </dd>
          </>
        )}
        <dt>{tr('总管')}</dt>
        <dd>
          {run.model}
          {!run.practice && !run.members.length && ' ' + tr('· 单人处理')}
        </dd>
        {run.members.length > 0 && (
          <>
            <dt>{tr('协作者')}</dt>
            <dd>
              {run.members.map((m) => (
                <p key={m}>
                  {m} · {run.memberModels[m]}
                  {run.independent &&
                    (m === run.members[0] || (run.twoReaders && m === run.members[1])) &&
                    ' ' + tr('· 独立初读')}
                </p>
              ))}
            </dd>
          </>
        )}
        {run.independent && (
          <>
            <dt>{tr('中性主题')}</dt>
            <dd>
              {run.topic}
              <p className="desk-caption">
                {run.practice
                  ? tr('固定演示，不实际选页。')
                  : run.stages?.some((s) => s.kind === 'select')
                    ? tr('成员先看授权目录，再自行选页。初读不提供研究问题、共读线索或他人初稿。')
                    : tr('仅按所给材料初读。')}
                {run.twoReaders &&
                  (run.differentModels ? tr('已要求两人使用不同模型。') : tr('两位成员各自完成后再对照。'))}
                {run.twoReaders &&
                  run.memberModels[run.members[0]] === run.memberModels[run.members[1]] &&
                  tr('两位初读者使用同一模型。')}
                {!run.practice &&
                  run.memberModels[run.members[0]] === run.model &&
                  tr('同一模型，分开初读，误判可能相关。')}
              </p>
            </dd>
          </>
        )}
        <dt>{tr('共读交接')}</dt>
        <dd>
          {run.chosen.length > 0 && (
            <p>
              {tr('发给总管')}
              {run.members.length > (run.twoReaders ? 2 : Number(run.independent)) && tr('及普通成员')}
            </p>
          )}
          {run.chosen.length === 0
            ? tr('未附私注')
            : run.chosen.map((s) => (
                <p key={s.noteId + s.part}>
                  {grants(run).length > 1 &&
                    tr('材料') + ' ' + (grants(run).findIndex((g) => g.sourceId === s.sourceId) + 1) + ' · '}
                  {tr('第 {page} 页 · 私注第 {version} 版 · {part}')
                    .replace('{page}', String(s.page))
                    .replace('{version}', String(s.noteVersion))
                    .replace('{part}', s.part === 'text' ? tr('批注') : tr('私注问题'))}{' '}
                  {s.value}
                </p>
              ))}
        </dd>
        {!!run.readingSelections?.length && (
          <>
            <dt>{tr('领读交接')}</dt>
            <dd>
              <div className="desk-line">
                <span>
                  {tr('发给总管{members}，独立初读者不会提前收到这些段落。').replace(
                    '{members}',
                    run.members.length > (run.twoReaders ? 2 : Number(run.independent))
                      ? tr('及普通成员')
                      : '',
                  )}
                </span>
                {onRemoveReading && (
                  <>
                    <div className="grow" />
                    <button type="button" className="text-btn" onClick={() => onRemoveReading('all')}>
                      {tr('移除全部领读交接')}
                    </button>
                  </>
                )}
              </div>
              {run.readingSelections.map((s, idx) => (
                <div key={`${s.readingId}:${s.revision}:${s.nodeId}:${s.sectionIndex}:${idx}`}>
                  <div className="desk-line">
                    <span className="desk-caption">
                      {tr('领读 {id} · 版本 {revision} · 节点 {node} · 第 {section} 节')
                        .replace('{id}', s.readingId)
                        .replace('{revision}', String(s.revision))
                        .replace('{node}', s.nodeId)
                        .replace('{section}', String(s.sectionIndex + 1))}
                      {s.originNumbers?.length
                        ? ' · ' + tr('材料 {numbers}').replace('{numbers}', s.originNumbers.join(tr('、')))
                        : ''}
                    </span>
                    {onRemoveReading && (
                      <>
                        <div className="grow" />
                        <button
                          type="button"
                          className="text-btn"
                          aria-label={tr('移除领读交接 {index}').replace('{index}', String(idx + 1))}
                          onClick={() => onRemoveReading(idx)}
                        >
                          {tr('移除')}
                        </button>
                      </>
                    )}
                  </div>
                  <p className="desk-quote">{s.value}</p>
                </div>
              ))}
            </dd>
          </>
        )}
        {!!run.stages?.length && (
          <>
            <dt>{tr('计划步骤')}</dt>
            <dd>{run.stages.map((item) => item.by + ' · ' + item.label).join(' → ')}</dd>
          </>
        )}
        {run.limits && run.mode === 'deep' && (
          <>
            <dt>{tr('研究规模')}</dt>
            <dd>
              {tr('最大深度 {depth} · 最多 {nodes} 个节点')
                .replace('{depth}', String(run.limits.max_depth))
                .replace('{nodes}', String(run.limits.max_nodes))}
            </dd>
          </>
        )}
        {run.generationResolved && (
          <>
            <dt>{tr('本版模型参数')}</dt>
            <dd>
              {Object.entries(run.generationResolved).map(([who, config]) => (
                <p key={who}>
                  {who} · {profileText(config)} · {config.endpoint}
                </p>
              ))}
              {Object.entries(run.generationByStage ?? {}).flatMap(([who, stages]) =>
                Object.entries(stages).map(([kind, config]) => (
                  <p key={who + ':' + kind}>
                    {who} · {stageNames[kind] ?? kind} · {profileText(config)} · {config.endpoint}
                  </p>
                )),
              )}
            </dd>
          </>
        )}
        <dt>{tr('调用额度')}</dt>
        <dd>
          {run.practice
            ? tr('本机固定演示 · 0 次模型调用')
            : tr('上限 {limit} 次，已用 {used} 次，还可用 {remaining} 次。费用按服务商计价。')
                .replace('{limit}', String(run.limit))
                .replace('{used}', String(run.used))
                .replace('{remaining}', String(Math.max(0, run.limit - run.used)))}
        </dd>
      </dl>
    </div>
  )
}

export function RunPage(props: RunProps) {
  const { run, actions, name } = props
  const [revoking, setRevoking] = useState(false)
  const [confirmRetry, setConfirmRetry] = useState(false)
  const { stages, finished, receipts } = progress(run)
  const waiting = receipts.some((r) => r.status === 'reserved')
  const uncertain = !run.practice && receipts.some((r) => r.status === 'unknown')
  const planned = run.status === 'planned',
    running = run.status === 'running',
    revoked = run.status === 'revoked'
  const paused = run.status === 'stopped' || run.status === 'interrupted'
  const remaining = Math.max(1, stages.length - finished)
  const available = run.practice || run.limit - run.used >= remaining
  const isNative = run.driver === 'native' || run.engine === 'native'
  const nativeEchoMismatch = isNative && (run.driver !== 'native' || typeof run.planApproval !== 'boolean')
  const nativeLaunched =
    run.driver === 'native' && !planned && !revoked && !!run.nativeRunId && run.nativeRunId === run.id
  const preview = run.workingText
  const act = (action: 'approve' | 'revoke' | 'stop' | 'resume' | 'close') =>
    actions.send(
      action === 'approve' && run.planVersion
        ? { action, runId: run.id, planVersion: run.planVersion }
        : { action, runId: run.id },
    )
  async function removeReading(target: number | 'all') {
    const remainingSelections =
      target === 'all'
        ? []
        : (run.readingSelections ?? [])
            .filter((_, i) => i !== target)
            .map(({ readingId, revision, nodeId, sectionIndex, value }) => ({
              readingId,
              revision,
              nodeId,
              sectionIndex,
              value,
            }))
    const next = await actions.send({
      action: 'plan',
      planVersion: 1,
      replacesRunId: run.id,
      sourceId: run.sourceId,
      first: run.first,
      last: run.last,
      ranges: allowed(run),
      ...(run.materials?.length
        ? { materials: run.materials.map(({ sourceId, ranges }) => ({ sourceId, ranges })) }
        : {}),
      ...(run.outputLanguage ? { outputLanguage: run.outputLanguage } : {}),
      ...(run.derivedFrom ? { derivedFrom: run.derivedFrom } : {}),
      ...(run.generationSettings ? { generationSettings: run.generationSettings } : {}),
      ...(run.rolesGeneration ? { rolesGeneration: run.rolesGeneration } : {}),
      ...(run.allowSupplement != null ? { allowSupplement: run.allowSupplement } : {}),
      ...(run.driver === 'native' || run.engine === 'native'
        ? { engine: 'native' as const, planApproval: run.planApproval ?? true }
        : {}),
      ...(run.method ? { method: run.method } : {}),
      mode: run.mode,
      question: run.question,
      practice: run.practice,
      model: run.model,
      members: run.members,
      memberModels: run.memberModels,
      limit: run.limit,
      independent: run.independent,
      twoReaders: run.twoReaders,
      differentModels: run.differentModels,
      topic: run.topic,
      chosen: run.chosen.map(({ noteId, noteVersion, part, value }) => ({
        noteId,
        noteVersion,
        part,
        value,
      })),
      ...(remainingSelections.length ? { readingSelections: remainingSelections } : {}),
    })
    const created = next?.runs[0]
    if (created && props.openRun) props.openRun(created.id)
  }
  async function approve() {
    if (nativeEchoMismatch) return
    const next = await act('approve')
    const updated = next?.runs.find((item) => item.id === run.id)
    if (
      updated &&
      props.openStudy &&
      (updated.driver === 'native' || run.driver === 'native') &&
      updated.nativeRunId &&
      updated.nativeRunId === updated.id &&
      updated.status !== 'planned'
    ) {
      props.openStudy(updated.nativeRunId)
    }
  }
  return (
    <article className="desk-run">
      <div className="desk-line">
        <span className="desk-status" role="status">
          {running && <LoaderCircle className="spin" />}
          {tr(statuses[run.status])}
        </span>
        <span>
          {run.mode === 'standard' ? tr('精简') : tr('深度')}
          {tr('研究')}
        </span>
        <div className="grow" />
        <span className="desk-caption">
          {run.practice
            ? tr('固定演示 · 0 次模型调用')
            : tr('{used} / {limit} 次调用 · 剩余 {remaining} 次')
                .replace('{used}', String(run.used))
                .replace('{limit}', String(run.limit))
                .replace('{remaining}', String(Math.max(0, run.limit - run.used)))}
        </span>
      </div>
      <h2>{run.question}</h2>
      {!revoked &&
        !run.practice &&
        (nativeLaunched ? <NativeUsage id={run.id} running={running} /> : <UsageDetails usage={run.usage} />)}
      {!revoked && !run.versions.length && preview && (
        <section aria-label={tr('工作稿预览')} className="desk-rule">
          <b>{tr('工作稿预览')}</b>
          <p className="desk-quote" style={{ whiteSpace: 'pre-wrap' }}>
            {preview}
          </p>
        </section>
      )}
      {run.outputLanguage && (
        <p className="desk-caption">
          {tr('研究输出语言')} · {run.outputLanguage}
        </p>
      )}
      {run.derivedFrom && (
        <p className="desk-caption">
          {tr('来源研究')} · {run.derivedFrom}
        </p>
      )}
      {!run.goalId && !run.practice && props.deepen && ['done', 'limited'].includes(run.status) && (
        <button className="secondary" onClick={props.deepen}>
          {tr('派生深度研究')}
        </button>
      )}
      {run.replacedBy && <p className="desk-caution">{tr('已另存修改后的计划，此版不再执行。')}</p>}
      {running && !run.practice && run.limit - run.used <= (props.warnRemaining ?? 1) && (
        <p role="status" className="desk-caution">
          {tr('接近本次调用上限，剩余 {remaining} 次。系统不会自动追加额度。').replace(
            '{remaining}',
            String(run.limit - run.used),
          )}
        </p>
      )}
      {run.phase && run.phase !== statuses[run.status] && <p className="desk-caption">{run.phase}</p>}
      <Alert text={deskError(run.error)} />
      {!run.versions.length && !!run.pending.length && (
        <div className="desk-caution">
          <strong>{tr('仍待核对')}</strong>
          {run.pending.map((item, i) => (
            <p key={i}>{item}</p>
          ))}
        </div>
      )}
      {revoked ? (
        <>
          <p className="desk-caption">
            {tr('本次授权已经撤回。手改稿与曾采用的版本只供本机查阅，引用须重新核实。')}
          </p>
          {run.archivedDraft && (
            <details>
              <summary>
                {tr('作者草稿 · 基于第 {version} 版').replace('{version}', String(run.archivedDraft.version))}
              </summary>
              <p className="desk-quote">{run.archivedDraft.body}</p>
              {run.archivedDraft.review && <p>{run.archivedDraft.review}</p>}
            </details>
          )}
          {run.archived?.map((v) => (
            <details key={v.number}>
              <summary>
                {tr('第 {version} 版 · {by}').replace('{version}', String(v.number)).replace('{by}', v.by)}
                {v.number === run.adopted && <> {tr('· 曾采用')}</>}
              </summary>
              <p style={{ whiteSpace: 'pre-wrap' }}>{v.body}</p>
            </details>
          ))}
        </>
      ) : planned ? (
        <Brief name={name} run={run} onRemoveReading={run.goalId ? undefined : removeReading} />
      ) : (
        <details>
          <summary>{tr('计划与授权范围')}</summary>
          <Brief name={name} run={run} />
        </details>
      )}
      {!revoked && !nativeLaunched && run.toolBindings && (
        <p className="desk-caption">
          {tr('允许提出的工具请求 {tools}。每次执行前确认。').replace(
            '{tools}',
            run.toolBindings.requires.map(toolName).join(tr('、')),
          )}
        </p>
      )}
      {!run.goalId && !revoked && !nativeLaunched && run.toolRequest && run.workspaceId && (
        <ResearchTool w={run.workspaceId} run={run} />
      )}
      {!revoked &&
        run.toolHistory?.map((op) => (
          <p key={op.id} className="desk-caption">
            {op.role} · {toolName(op.tool)} ·{' '}
            {op.state === 'done'
              ? tr('操作已完成')
              : op.state === 'abandoned'
                ? tr('结果未知，已结束等待')
                : tr('已拒绝')}
          </p>
        ))}
      {!revoked && !planned && !nativeLaunched && <Progress run={run} />}
      {!run.goalId && props.expandable && !revoked && !run.practice && !nativeLaunched && (
        <Assignments key={run.id} run={run} actions={actions} />
      )}
      {!run.practice &&
        !revoked &&
        !nativeLaunched &&
        run.allowSupplement != null &&
        run.stages?.some((s) => s.kind === 'evidence') && (
          <div className="desk-line desk-caption">
            {run.allowSupplement
              ? tr('定向补证上限为一次，须为余下步骤留足额度。')
              : tr('已关闭可选补证，其他工作照常进行。')}
            {!run.goalId &&
              run.allowSupplement &&
              (running || paused) &&
              !run.stages.some((s) => s.readPages) && (
                <button
                  className="text-btn"
                  disabled={actions.busy}
                  onClick={() => actions.send({ action: 'declineSupplement', runId: run.id })}
                >
                  {tr('拒绝追加补证')}
                </button>
              )}
          </div>
        )}
      {paused && !nativeLaunched && waiting && (
        <p className="desk-caution" role="status">
          {tr('有请求仍在处理中，请刷新核对后再继续。')}
        </p>
      )}
      {paused && !nativeLaunched && uncertain && (
        <p className="desk-caution" role="alert">
          {tr('上次请求未收到完整回执，可能已计费。继续可能重新发送并占用剩余额度。')}
        </p>
      )}
      {planned && nativeEchoMismatch && (
        <p className="desk-caution" role="alert">
          {tr('服务未确认原生调度或审批策略，已阻止批准以避免自动降级。')}
        </p>
      )}
      {run.goalId ? (
        <div className="desk-line desk-actions">
          <span className="desk-caption">{tr('请从关联目标管理执行、预算和授权。')}</span>
          {props.openGoal && (
            <button className="secondary" onClick={() => props.openGoal?.(run.goalId!)}>
              {tr('打开关联目标')}
            </button>
          )}
        </div>
      ) : nativeLaunched && !revoking ? (
        <div className="desk-line desk-actions">
          <span className="desk-caption">
            {tr('此研究已由原生调度接管，请在原生研究视图中查看进度与执行控制。')}
          </span>
          <div className="grow" />
          <button className="text-btn" disabled={actions.busy} onClick={() => setRevoking(true)}>
            {tr('撤回授权')}
          </button>
          {props.openStudy && (
            <button className="primary" onClick={() => props.openStudy!(run.nativeRunId!)}>
              {tr('前往原生研究视图')}
            </button>
          )}
        </div>
      ) : (
        !revoked && (
          <fieldset className="desk-line desk-actions" disabled={actions.busy}>
            {revoking ? (
              <>
                <span className="desk-caution">
                  {tr(
                    '撤回将停止研究，清除交接记录、依据和未采用的模型稿。手改稿和已采用稿只留本机查阅。使用本次重读记录的后续研究会一并撤权。已发出的内容无法收回。',
                  )}
                </span>
                <button className="secondary" onClick={() => setRevoking(false)}>
                  {tr('取消')}
                </button>
                <button className="secondary" onClick={() => act('revoke')}>
                  {tr('确认撤回')}
                </button>
              </>
            ) : (
              <>
                <button className="text-btn" onClick={() => setRevoking(true)}>
                  {tr('撤回授权')}
                </button>
                <div className="grow" />
                {planned && props.editPlan && (
                  <button className="secondary" onClick={props.editPlan}>
                    {tr('修改计划')}
                  </button>
                )}
                {planned && (
                  <button className="primary" disabled={nativeEchoMismatch} onClick={approve}>
                    <Play />
                    {tr('批准并开始')}
                  </button>
                )}
                {running && (
                  <button className="secondary" onClick={() => act('stop')}>
                    <Square />
                    {tr('停止研究')}
                  </button>
                )}
                {paused &&
                  !run.toolRequest &&
                  !run.extension &&
                  !waiting &&
                  (available ? (
                    confirmRetry && uncertain ? (
                      <>
                        <button className="secondary" onClick={() => setConfirmRetry(false)}>
                          {tr('暂不继续')}
                        </button>
                        <button className="primary" onClick={() => act('resume')}>
                          {tr('确认继续')}
                        </button>
                      </>
                    ) : (
                      <button
                        className="primary"
                        onClick={() => (uncertain ? setConfirmRetry(true) : act('resume'))}
                      >
                        <Play />
                        {tr('按原计划继续')}
                      </button>
                    )
                  ) : (
                    <span className="desk-caption">
                      {run.used >= run.limit
                        ? tr('调用额度已用尽。')
                        : tr('剩余额度不足以完成其余 {remaining} 个步骤。').replace(
                            '{remaining}',
                            String(remaining),
                          )}
                    </span>
                  ))}
                {paused && !run.extension && !run.toolRequest && !waiting && run.canClose && (
                  <button className="secondary" onClick={() => act('close')}>
                    {tr('结束研究并取回阶段稿')}
                  </button>
                )}
              </>
            )}
          </fieldset>
        )
      )}
      {!run.goalId && !revoked && !nativeLaunched && (
        <Inquiries run={run} actions={actions} read={props.read} />
      )}
      {!revoked && !run.versions.length && !!run.issues.length && (
        <IssueList items={run.issues} read={props.read} />
      )}
      {!revoked && <Records run={run} read={props.read} />}
      {!!run.versions.length && !revoked && <Manuscript key={run.id} {...props} />}
    </article>
  )
}

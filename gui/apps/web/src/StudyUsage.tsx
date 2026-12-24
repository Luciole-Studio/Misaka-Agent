import { tr } from './locale'
import { useGet, paths, type Study, type StudyUsage } from './api'

function count(n: number | null) {
  return n == null ? tr('未知') : n.toLocaleString()
}

function prefixKindLabel(kind: string): string {
  switch (kind) {
    case 'first_request':
      return tr('首次请求')
    case 'append_only':
      return tr('前缀复用')
    case 'model_changed':
      return tr('切换模型')
    case 'system_changed':
      return tr('系统提示变更')
    case 'tools_changed':
      return tr('工具列表变更')
    case 'history_mutated':
      return tr('历史消息变更')
    case 'ttl_expired':
      return tr('缓存窗口过期')
    default:
      return kind
  }
}

export function UsageDetails({ usage }: { usage?: StudyUsage }) {
  if (!usage) return null
  const promptTotal = (usage.input ?? 0) + (usage.cacheRead ?? 0)
  const cacheRate =
    promptTotal > 0 && (usage.cacheRead ?? 0) > 0
      ? ((usage.cacheRead! / promptTotal) * 100).toFixed(1)
      : null
  const prefix = usage.prefixAttribution
  const recentChanged =
    prefix?.recent?.filter((item) => item.kind !== 'first_request' && item.kind !== 'append_only') ?? []
  return (
    <details className="desk-caption study-usage">
      <summary>
        {tr('已确认用量')} {count(usage.total)} tokens
        {cacheRate && <> · {tr('缓存命中 {rate}%').replace('{rate}', cacheRate)}</>}
        {usage.estimatedCostUsd != null && <> · USD {Number(usage.estimatedCostUsd.toPrecision(4))}</>}
        {usage.unknown > 0 && <> · {tr('用量未知 {count} 次').replace('{count}', count(usage.unknown))}</>}
        {usage.inFlight > 0 && <> · {tr('在途 {count} 次').replace('{count}', count(usage.inFlight))}</>}
      </summary>
      <div>
        {tr('输入 {input}（含缓存命中 {cache}）')
          .replace('{input}', count(usage.input))
          .replace('{cache}', count(usage.cacheRead))}
        {' · '}
        {tr('输出 {output}（含推理 {reasoning}）')
          .replace('{output}', count(usage.output))
          .replace('{reasoning}', count(usage.reasoning))}
      </div>
      {usage.unknown > 0 && (
        <div>
          {tr('未知请求暂留额度')} {count(usage.held)} tokens
        </div>
      )}
      {usage.estimatedCostUsd != null && (
        <div>
          {tr('已确认部分估算费用')} USD {Number(usage.estimatedCostUsd.toPrecision(6))}
        </div>
      )}
      {prefix && prefix.total > 0 && (
        <div>
          {tr('前缀归因：共 {total} 次请求（前缀复用 {reused} 次，变动 {changed} 次）')
            .replace('{total}', String(prefix.total))
            .replace('{reused}', String(prefix.appendOnly))
            .replace('{changed}', String(prefix.changed))}
          {recentChanged.length > 0 && (
            <span>
              {' · '}
              {tr('最近变动：')}
              {recentChanged
                .slice(-3)
                .map((item) =>
                  item.index != null
                    ? `${prefixKindLabel(item.kind)} (#${item.index + 1})`
                    : prefixKindLabel(item.kind),
                )
                .join(' · ')}
            </span>
          )}
        </div>
      )}
      {usage.incomplete && <div>{tr('用量记录不完整')}</div>}
    </details>
  )
}

export function NativeUsage({ id, running }: { id: string; running: boolean }) {
  const { data } = useGet<Study>(paths.study(id), true, running ? 6000 : false)
  return <UsageDetails usage={data?.budget?.usage} />
}

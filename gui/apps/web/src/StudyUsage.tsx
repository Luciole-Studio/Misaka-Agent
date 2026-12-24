import { tr } from './locale'
import { useGet, paths, type Study, type StudyUsage } from './api'

function count(n: number | null) {
  return n == null ? tr('未知') : n.toLocaleString()
}

export function UsageDetails({ usage }: { usage?: StudyUsage }) {
  if (!usage) return null
  const promptTotal = (usage.input ?? 0) + (usage.cacheRead ?? 0)
  const cacheRate =
    promptTotal > 0 && (usage.cacheRead ?? 0) > 0
      ? ((usage.cacheRead! / promptTotal) * 100).toFixed(1)
      : null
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
      {usage.incomplete && <div>{tr('用量记录不完整')}</div>}
    </details>
  )
}

export function NativeUsage({ id, running }: { id: string; running: boolean }) {
  const { data } = useGet<Study>(paths.study(id), true, running ? 6000 : false)
  return <UsageDetails usage={data?.budget?.usage} />
}

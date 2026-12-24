import type { Generation, Material, Setup } from './api'
import { modelLabel } from './api'
import { profileText } from './GenerationControls'
import { tr } from './locale'
import type { MethodChoice } from './Marketplace'
import { Alert, Dialog } from './Panels'

export interface ConfirmSendModalProps {
  setup: Setup
  provider?: { baseUrl?: string | null }
  capability?: { endpoint?: string }
  once: Generation
  selectedMethods: MethodChoice[]
  summaryModel: string
  summaryCaps?: { endpoint: string }
  hasNonExtractHistory: boolean
  confirmSelection: Material[]
  handoffChanged: boolean
  busy: boolean
  live: boolean
  onClose: () => void
  onConfirm: () => void
}

export function ConfirmSendModal({
  setup,
  provider,
  capability,
  once,
  selectedMethods,
  summaryModel,
  summaryCaps,
  hasNonExtractHistory,
  confirmSelection,
  handoffChanged,
  busy,
  live,
  onClose,
  onConfirm,
}: ConfirmSendModalProps) {
  return (
    <Dialog title={tr('确认发送给模型')} close={onClose}>
      <p className="explain">
        {tr('接收模型')}　
        <b>
          {modelLabel(setup, setup.provider + '/' + setup.model)}
          {capability && (
            <small> · {profileText({ ...setup.preferences?.generationSettings, ...once })}</small>
          )}
        </b>
      </p>
      {provider?.baseUrl && (
        <p className="explain">
          {tr('接收网关')}　<bdi>{capability?.endpoint || provider.baseUrl}</bdi>
        </p>
      )}
      {selectedMethods.length > 0 && (
        <p className="explain">
          {tr('使用研究方法')} · {selectedMethods.map((m) => m.title + ' ' + m.version).join(' → ')}
        </p>
      )}
      {summaryCaps && (
        <p className="explain">
          {tr('需要压缩对话时，摘要由 {model} 处理 · {endpoint} · {profile}')
            .replace('{model}', modelLabel(setup, summaryModel))
            .replace('{endpoint}', summaryCaps.endpoint)
            .replace('{profile}', profileText(setup.preferences?.stageGeneration?.summary || {}))}
        </p>
      )}
      <p className="explain">
        {tr('将发送本次问题{history}{materials}。请确认内容适合交给该服务，调用可能产生费用。')
          .replace('{history}', hasNonExtractHistory ? tr('、相关对话历史') : '')
          .replace('{materials}', confirmSelection.length ? tr('和下列材料的相关摘录') : '')}
      </p>
      {confirmSelection.length > 0 && (
        <ul className="explain">
          {confirmSelection.map((d) => (
            <li key={d.id}>{d.name}</li>
          ))}
        </ul>
      )}
      {handoffChanged && <Alert text={tr('模型、会话或材料范围已经变化。请取消后重新核对。')} />}
      <div className="foot">
        <button className="secondary" onClick={onClose}>
          {tr('取消')}
        </button>
        <button className="primary" disabled={handoffChanged || busy || !live} onClick={onConfirm}>
          {tr('确认发送')}
        </button>
      </div>
    </Dialog>
  )
}

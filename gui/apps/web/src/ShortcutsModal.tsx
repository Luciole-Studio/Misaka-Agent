import { tr } from './locale'
import { Dialog } from './Panels'

export interface ShortcutsModalProps {
  canGoals?: boolean
  demo?: boolean
  onClose: () => void
}

function modifierLabel(): string {
  if (typeof navigator === 'undefined') return 'Ctrl'
  const platform = navigator.platform || navigator.userAgent || ''
  return /Mac|iPhone|iPad|iPod/i.test(platform) ? '⌘' : 'Ctrl'
}

export function ShortcutsModal({ canGoals = true, demo = false, onClose }: ShortcutsModalProps) {
  const mod = modifierLabel()
  const items: Array<{ keys: string[]; label: string }> = [
    { keys: [mod, 'K'], label: tr('搜索对话与消息') },
    { keys: [mod, 'O'], label: tr('打开材料库') },
    { keys: [mod, 'Shift', 'N'], label: tr('新建对话') },
    ...(canGoals ? [{ keys: [mod, 'G'], label: tr('打开持续目标') }] : []),
    ...(!demo ? [{ keys: [mod, ','], label: tr('打开模型设置') }] : []),
    { keys: [mod, 'B'], label: tr('展开或收起侧栏') },
    { keys: [mod, '/'], label: tr('聚焦输入框') },
    { keys: [mod, '?'], label: tr('打开快捷键速查') },
    { keys: ['Esc'], label: tr('关闭当前弹窗或收起导航') },
  ]

  return (
    <Dialog title={tr('快捷键速查')} close={onClose}>
      <dl className="shortcuts-list">
        {items.map((item) => (
          <div className="shortcuts-row" key={item.keys.join('+')}>
            <dt>{item.label}</dt>
            <dd>
              {item.keys.map((k, idx) => (
                <span key={k}>
                  {idx > 0 && <span className="shortcuts-plus">+</span>}
                  <kbd>{k}</kbd>
                </span>
              ))}
            </dd>
          </div>
        ))}
      </dl>
      <div className="foot">
        <button type="button" className="primary" onClick={onClose}>
          {tr('知道了')}
        </button>
      </div>
    </Dialog>
  )
}

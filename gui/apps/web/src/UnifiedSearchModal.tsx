import { useEffect, useRef, useState, type ComponentProps } from 'react'
import { GlobalSearch } from './GlobalSearch'
import { ProjectSearch } from './Workbench'
import { tr, useLocale } from './locale'

export interface UnifiedSearchModalProps {
  initialScope?: 'project' | 'global'
  canGlobal: boolean
  projectProps: ComponentProps<typeof ProjectSearch>
  globalProps: ComponentProps<typeof GlobalSearch>
}

export function UnifiedSearchModal({
  initialScope = 'project',
  canGlobal,
  projectProps,
  globalProps,
}: UnifiedSearchModalProps) {
  useLocale()
  const [scope, setScope] = useState<'project' | 'global'>(
    initialScope === 'global' && canGlobal ? 'global' : 'project',
  )

  const tabs = useRef<HTMLDivElement>(null)
  const previousScope = useRef(scope)
  useEffect(() => {
    if (previousScope.current !== scope) {
      tabs.current?.querySelector<HTMLButtonElement>('[aria-selected="true"]')?.focus()
      previousScope.current = scope
    }
  }, [scope])

  const scopeTabs = canGlobal ? (
    <div ref={tabs} className="unified-search-tabs" role="tablist" aria-label={tr('切换搜索范围')}>
      <button
        type="button"
        role="tab"
        aria-selected={scope === 'project'}
        className={scope === 'project' ? 'secondary' : 'text-btn'}
        onClick={() => setScope('project')}
      >
        {tr('当前项目')}
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={scope === 'global'}
        className={scope === 'global' ? 'secondary' : 'text-btn'}
        onClick={() => setScope('global')}
      >
        {tr('跨项目搜索')}
      </button>
    </div>
  ) : undefined

  return scope === 'global' && canGlobal ? (
    <GlobalSearch {...globalProps} headerExtra={scopeTabs} />
  ) : (
    <ProjectSearch {...projectProps} headerExtra={scopeTabs} />
  )
}

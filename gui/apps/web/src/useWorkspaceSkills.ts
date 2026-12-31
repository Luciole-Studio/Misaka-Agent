import { useCallback, useMemo } from 'react'
import { paths, url, useGet, type StoreCatalog } from './api'
import type { Catalog } from './Marketplace'

export type WorkspaceInstalled = Catalog['installed'][string]
export type WorkspaceMethod = Catalog['catalog'][number]

export const workspaceMarketPath = (w: string) => '/workspaces/' + url(w) + '/market'

export function useWorkspaceSkills(w: string, enabled = true) {
  const active = enabled && !!w
  const marketPath = workspaceMarketPath(w)
  const market = useGet<Catalog>(marketPath, active)
  const store = useGet<StoreCatalog>(paths.storeCatalog(w), active)

  const merged = useMemo(() => {
    const installedMap: Record<string, WorkspaceInstalled> = { ...(market.data?.installed ?? {}) }
    const catalog: WorkspaceMethod[] = [...(market.data?.catalog ?? [])]
    const seenIds = new Set(catalog.map((m) => m.id))

    for (const item of store.data?.items ?? []) {
      if (!item.installed || !item.enabled) continue
      if (seenIds.has(item.id)) {
        if (!installedMap[item.id]) {
          installedMap[item.id] = {
            version: item.version || 'bundled',
            digest: item.digest || '',
            enabled: true,
            role: item.role || '',
          }
        }
        continue
      }
      seenIds.add(item.id)
      catalog.push({
        id: item.id,
        title: item.title,
        category: item.category,
        inputs: item.inputs || '',
        result: item.description,
        example: item.example || '',
        instruction: '',
        revision: '',
        latest: item.latest || item.version || 'bundled',
        hashes: {},
        requires: item.requires,
      })
      installedMap[item.id] = {
        version: item.version || 'bundled',
        digest: item.digest || '',
        enabled: true,
        role: item.role || '',
      }
    }

    return { catalog, installedMap }
  }, [market.data, store.data])

  const refetch = useCallback(async () => {
    await Promise.all([market.refetch(), store.refetch()])
  }, [market.refetch, store.refetch])

  return {
    data: market.data,
    storeData: store.data,
    catalog: merged.catalog,
    installedMap: merged.installedMap,
    error: market.error,
    refetch,
  }
}

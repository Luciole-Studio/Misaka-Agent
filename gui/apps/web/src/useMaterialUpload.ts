import { useState, type Dispatch, type SetStateAction } from 'react'
import { api, err, paths, refresh, type ErrorAction, type Material } from './api'
import { tr } from './locale'

export interface UseMaterialUploadOptions {
  canReading: boolean
  localOnlyIds?: string[]
  ensureWorkspace: () => Promise<string>
  pick: Dispatch<SetStateAction<string[]>>
  notice: (text: string, bad?: boolean, action?: ErrorAction) => void
  noticeError: (e: unknown) => void
  onRequireDemo: () => void
}

export function useMaterialUpload({
  canReading,
  localOnlyIds,
  ensureWorkspace,
  pick,
  notice,
  noticeError,
  onRequireDemo,
}: UseMaterialUploadOptions) {
  const [uploading, setUploading] = useState(false)
  const [over, setOver] = useState(false)

  async function uploadFiles(files: File[]) {
    if (!files.length || uploading) return
    if (!canReading) {
      onRequireDemo()
      return
    }
    setUploading(true)
    const results: Material[] = []
    const failures: string[] = []
    try {
      const workspace = await ensureWorkspace()
      for (const f of files) {
        if (f.size > 32 * 1024 * 1024 || !f.name.match(/\.(pdf|md|txt)$/i)) {
          failures.push(tr('{file} 仅支持 32 MB 以内的 PDF、MD、TXT').replace('{file}', f.name))
          continue
        }
        try {
          const material = await api.file(paths.sources(workspace), f)
          results.push(material)
        } catch (e) {
          failures.push(f.name + ' · ' + err(e))
        }
      }
      await refresh(paths.sources(workspace))
      const restrictedIds = new Set(localOnlyIds ?? [])
      const autoPickable = results
        .filter((d) => !restrictedIds.has(d.id) && !d.needsOcr)
        .map((d) => d.id)
      let skippedByCap = 0
      pick((old) => {
        const merged = [...new Set([...old, ...autoPickable])]
        skippedByCap = Math.max(0, merged.length - 12)
        return merged.slice(0, 12)
      })
      const skippedRestricted = results.filter((d) => restrictedIds.has(d.id)).length
      const hasOcr = results.some((d) => d.needsOcr)
      if (failures.length) {
        const prefix = results.length
          ? tr('已导入 {count} 份材料').replace('{count}', String(results.length)) + ' · '
          : ''
        notice(prefix + failures.slice(0, 3).join(' · '), true)
      } else if (hasOcr && skippedByCap > 0)
        notice(
          tr('已导入 {count} 份材料，已自动选中前 12 份，其余已存入材料库').replace(
            '{count}',
            String(results.length),
          ) +
            ' · ' +
            tr('扫描件需要文字识别'),
          false,
          'library',
        )
      else if (hasOcr)
        notice(
          tr('已导入 {count} 份材料，扫描件需要文字识别').replace('{count}', String(results.length)),
          false,
          'library',
        )
      else if (skippedByCap > 0)
        notice(
          tr('已导入 {count} 份材料，已自动选中前 12 份，其余已存入材料库').replace(
            '{count}',
            String(results.length),
          ),
        )
      else if (skippedRestricted > 0)
        notice(
          tr('已导入 {count} 份材料，受限材料未自动选中，可在材料库查看').replace(
            '{count}',
            String(results.length),
          ),
        )
      else notice(tr('已导入 {count} 份材料').replace('{count}', String(results.length)))
    } catch (e) {
      noticeError(e)
    } finally {
      setUploading(false)
    }
  }

  return { uploading, over, setOver, uploadFiles }
}

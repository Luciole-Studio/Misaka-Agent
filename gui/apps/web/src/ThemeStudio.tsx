import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, Copy, Download, RotateCcw, ShieldAlert, ShieldCheck, Trash2, Upload } from 'lucide-react'
import {
  api,
  err,
  paths,
  refresh,
  saveBlob,
  useGet,
  type ThemeCatalogResponse,
  type ThemeContrastReport,
  type ThemeImportResponse,
  type ThemeModeAnchors,
  type ThemePreviewResponse,
  type ThemeRecord,
} from './api'
import {
  applyAppearance,
  applyExtensionThemeRecord,
  applyLivePreviewTokens,
  clearExtensionTheme,
  currentThemeId,
} from './Appearance'
import { tr, useLocale } from './locale'

export interface ThemeStudioProps {
  mode: 'dark' | 'light'
  onApplied: () => void
}

type AnchorFieldKey = 'bg' | 'fg' | 'accent' | 'surface' | 'sidebar'
const ANCHOR_FIELDS: Array<{ key: AnchorFieldKey; label: () => string; hexLabel: () => string }> = [
  { key: 'bg', label: () => tr('背景'), hexLabel: () => tr('背景 HEX') },
  { key: 'fg', label: () => tr('文字'), hexLabel: () => tr('文字 HEX') },
  { key: 'accent', label: () => tr('强调色'), hexLabel: () => tr('强调色 HEX') },
  { key: 'surface', label: () => tr('面板表面'), hexLabel: () => tr('面板表面 HEX') },
  { key: 'sidebar', label: () => tr('侧栏底色'), hexLabel: () => tr('侧栏底色 HEX') },
]

const HEX6_RE = /^#[0-9a-f]{6}$/i

function slugifyId(raw: string, existingIds: Set<string>): string {
  const trimmed = raw.trim()
  const cleaned = trimmed
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .replace(/-{2,}/g, '-')
    .slice(0, 56)
  let base = cleaned && /^[a-z0-9]/.test(cleaned) ? cleaned : ''
  if (!base) {
    // Deterministic FNV-1a 32-bit hash for non-ASCII names (e.g. Chinese) so distinct names never collide
    let hash = 2166136261
    for (let i = 0; i < trimmed.length; i++) {
      hash ^= trimmed.charCodeAt(i)
      hash = Math.imul(hash, 16777619)
    }
    base = 'custom-' + (hash >>> 0).toString(16).padStart(8, '0').slice(0, 6)
  }
  let candidate = base
  let n = 2
  while (existingIds.has(candidate)) {
    candidate = `${base}-${n++}`
  }
  return candidate
}

function formatLabel(fmt: ThemeImportResponse['detectedFormat']): string {
  if (fmt === 'ghostty') return 'Ghostty'
  if (fmt === 'dsh-json') return 'DSH JSON'
  return 'Misaka JSON v1'
}

function ContrastReadout({ report }: { report?: ThemeContrastReport | null }) {
  if (!report) return null
  return (
    <div className="theme-contrast-bar" role="status" aria-label={tr('对比度检查')}>
      <span className={'theme-contrast-pill' + (report.passed ? ' ok' : ' warn')}>
        {report.passed ? <ShieldCheck size={13} /> : <ShieldAlert size={13} />}
        {report.passed ? tr('通过 WCAG') : tr('对比度偏低')}
      </span>
      <span className="theme-contrast-pill">
        {tr('正文')} {report.textOnSurface0.toFixed(1)}:1
      </span>
      <span className="theme-contrast-pill">
        {tr('次要')} {report.mutedOnSurface0.toFixed(1)}:1
      </span>
      <span className="theme-contrast-pill">
        {tr('强调')} {report.accentOnSurface0.toFixed(1)}:1
      </span>
      <span className="theme-contrast-pill">
        {tr('按钮字')} {report.onAccentOnAccent.toFixed(1)}:1
      </span>
    </div>
  )
}

export function ThemeStudio({ mode, onApplied }: ThemeStudioProps) {
  useLocale()
  const catalogQ = useGet<ThemeCatalogResponse>(paths.themes, true)
  const [activeId, setActiveId] = useState(currentThemeId)
  const [draftAnchors, setDraftAnchors] = useState<Record<'light' | 'dark', ThemeModeAnchors> | null>(null)
  const [draftUiFont, setDraftUiFont] = useState('system')
  const [draftCodeFont, setDraftCodeFont] = useState('mono')
  const [draftName, setDraftName] = useState('')
  const [draftSlug, setDraftSlug] = useState('')
  const [slugTouched, setSlugTouched] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [previewContrast, setPreviewContrast] = useState<ThemeContrastReport | null>(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)

  const [importText, setImportText] = useState('')
  const [importFilename, setImportFilename] = useState('')
  const [importPreview, setImportPreview] = useState<ThemeImportResponse | null>(null)
  const [importId, setImportId] = useState('')
  const [importLabel, setImportLabel] = useState('')

  const [busy, setBusy] = useState(false)
  const [statusMsg, setStatusMsg] = useState('')
  const [errorMsg, setErrorMsg] = useState('')
  const fileInputRef = useRef<HTMLInputElement>(null)
  const previewingRef = useRef(false)
  const previewSeq = useRef(0)
  const mounted = useRef(false)
  function stopPreview() {
    previewSeq.current++
    previewingRef.current = false
    setPreviewing(false)
  }

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      previewSeq.current++
      if (previewingRef.current) applyAppearance()
    }
  }, [])

  const prevModeRef = useRef(mode)
  useEffect(() => {
    if (prevModeRef.current !== mode) {
      prevModeRef.current = mode
      if (previewingRef.current) applyAppearance()
      stopPreview()
    }
  }, [mode])

  const allThemes = useMemo(
    () => [...(catalogQ.data?.presets ?? []), ...(catalogQ.data?.custom ?? [])],
    [catalogQ.data],
  )
  const existingIdSet = useMemo(() => new Set(allThemes.map((t) => t.id)), [allThemes])
  const builtinThemes = useMemo(
    () => (catalogQ.data?.presets ?? []).filter((t) => t.group === 'builtin'),
    [catalogQ.data],
  )
  const communityThemes = useMemo(
    () => (catalogQ.data?.presets ?? []).filter((t) => t.group === 'community'),
    [catalogQ.data],
  )
  const customThemes = catalogQ.data?.custom ?? []

  const activeTheme = useMemo(
    () => allThemes.find((t) => t.id === activeId) ?? builtinThemes[0] ?? null,
    [allThemes, activeId, builtinThemes],
  )

  useEffect(() => {
    if (!activeTheme) return
    setDraftAnchors({
      light: { ...activeTheme.anchors.light },
      dark: { ...activeTheme.anchors.dark },
    })
    setDraftUiFont(activeTheme.uiFont || 'system')
    setDraftCodeFont(activeTheme.codeFont || 'mono')
  }, [activeTheme?.id])

  useEffect(() => {
    setPreviewContrast(activeTheme?.contrast?.[mode] ?? null)
  }, [activeTheme?.id, mode])

  function selectTheme(record: ThemeRecord) {
    stopPreview()
    setConfirmDeleteId(null)
    setErrorMsg('')
    setStatusMsg('')
    setActiveId(record.id)
    applyExtensionThemeRecord(record, mode)
    onApplied()
  }

  function resetToDefault() {
    stopPreview()
    setConfirmDeleteId(null)
    setErrorMsg('')
    setActiveId('classic')
    clearExtensionTheme(mode)
    setStatusMsg(tr('已恢复经典默认主题'))
    onApplied()
  }

  async function requestPreview(
    nextAnchors: ThemeModeAnchors,
    nextUiFont = draftUiFont,
    nextCodeFont = draftCodeFont,
  ) {
    const seq = ++previewSeq.current
    if (!HEX6_RE.test(nextAnchors.bg) || !HEX6_RE.test(nextAnchors.fg) || !HEX6_RE.test(nextAnchors.accent)) {
      return
    }
    setErrorMsg('')
    const payload: Record<string, string> = {
      bg: nextAnchors.bg,
      fg: nextAnchors.fg,
      accent: nextAnchors.accent,
    }
    if (nextAnchors.surface && HEX6_RE.test(nextAnchors.surface)) payload.surface = nextAnchors.surface
    if (nextAnchors.sidebar && HEX6_RE.test(nextAnchors.sidebar)) payload.sidebar = nextAnchors.sidebar
    try {
      const res = await api.post<ThemePreviewResponse>(paths.themePreview, {
        mode,
        anchors: payload,
      })
      if (!mounted.current || seq !== previewSeq.current) return
      previewingRef.current = true
      setPreviewing(true)
      setPreviewContrast(res.contrast)
      applyLivePreviewTokens(res.tokens, mode, nextUiFont, nextCodeFont)
    } catch (e) {
      if (mounted.current && seq === previewSeq.current) setErrorMsg(err(e))
    }
  }

  function updateAnchor(key: AnchorFieldKey, rawValue: string, triggerPreview: boolean) {
    if (!draftAnchors) return
    previewSeq.current++
    const nextModeAnchors: ThemeModeAnchors = { ...draftAnchors[mode], [key]: rawValue }
    const nextAll = { ...draftAnchors, [mode]: nextModeAnchors }
    setDraftAnchors(nextAll)
    if (triggerPreview && HEX6_RE.test(rawValue)) {
      void requestPreview(nextModeAnchors)
    }
  }

  function cancelPreview() {
    stopPreview()
    setErrorMsg('')
    applyAppearance()
    if (activeTheme) {
      setDraftAnchors({
        light: { ...activeTheme.anchors.light },
        dark: { ...activeTheme.anchors.dark },
      })
      setDraftUiFont(activeTheme.uiFont || 'system')
      setDraftCodeFont(activeTheme.codeFont || 'mono')
      setPreviewContrast(activeTheme.contrast?.[mode] ?? null)
    }
  }

  async function saveCustomTheme() {
    if (!draftAnchors || busy) return
    const label = draftName.trim()
    const id = (draftSlug.trim() || slugifyId(label, existingIdSet)).trim()
    if (!label) {
      setErrorMsg(tr('请填写主题名称。'))
      return
    }
    setBusy(true)
    setErrorMsg('')
    setStatusMsg('')
    try {
      const res = await api.post<{ theme: ThemeRecord }>(paths.themes, {
        id,
        label,
        anchors: draftAnchors,
        uiFont: draftUiFont,
        codeFont: draftCodeFont,
      })
      await refresh(paths.themes)
      stopPreview()
      setActiveId(res.theme.id)
      applyExtensionThemeRecord(res.theme, mode)
      setDraftName('')
      setDraftSlug('')
      setSlugTouched(false)
      setStatusMsg(tr('已保存并启用主题：{name}').replace('{name}', res.theme.label))
      onApplied()
    } catch (e) {
      setErrorMsg(err(e))
    } finally {
      setBusy(false)
    }
  }

  async function deleteCustomTheme(id: string) {
    if (busy) return
    setBusy(true)
    setErrorMsg('')
    setStatusMsg('')
    try {
      await api.del(paths.themeById(id))
      await refresh(paths.themes)
      setConfirmDeleteId(null)
      if (activeId === id) {
        stopPreview()
        setActiveId('classic')
        clearExtensionTheme(mode)
      }
      setStatusMsg(tr('已删除自定义主题'))
      onApplied()
    } catch (e) {
      setErrorMsg(err(e))
    } finally {
      setBusy(false)
    }
  }

  function resetImportPreview() {
    previewSeq.current++
    setImportPreview(null)
    setImportId('')
    setImportLabel('')
    if (importPreview && previewingRef.current) {
      stopPreview()
      applyAppearance()
    }
  }

  async function runImport(dryRun: boolean) {
    if (busy || !importText.trim()) return
    const seq = ++previewSeq.current
    setBusy(true)
    setErrorMsg('')
    setStatusMsg('')
    try {
      const res = await api.post<ThemeImportResponse>(paths.themeImport, {
        content: importText,
        filename: importFilename,
        ...(importId.trim() ? { id: importId.trim() } : {}),
        ...(importLabel.trim() ? { label: importLabel.trim() } : {}),
        dryRun,
      })
      if (dryRun) {
        if (!mounted.current || seq !== previewSeq.current) return
        previewingRef.current = true
        setImportPreview(res)
        setImportId(res.theme.id)
        setImportLabel(res.theme.label)
        applyLivePreviewTokens(res.theme.tokens[mode], mode, res.theme.uiFont, res.theme.codeFont)
        setPreviewing(true)
      } else {
        await refresh(paths.themes)
        setImportPreview(null)
        setImportText('')
        setImportFilename('')
        setImportId('')
        setImportLabel('')
        stopPreview()
        setActiveId(res.theme.id)
        applyExtensionThemeRecord(res.theme, mode)
        setStatusMsg(tr('已导入并启用主题：{name}').replace('{name}', res.theme.label))
        onApplied()
      }
    } catch (e) {
      setErrorMsg(err(e))
    } finally {
      setBusy(false)
    }
  }

  function buildExportJson(): string {
    const src = activeTheme
    if (!src) return ''
    return JSON.stringify(
      {
        schemaVersion: 1,
        id: src.id,
        label: src.label,
        description: src.description || '',
        uiFont: src.uiFont || 'system',
        codeFont: src.codeFont || 'mono',
        light: src.anchors.light,
        dark: src.anchors.dark,
      },
      null,
      2,
    )
  }

  async function copyCurrentJson() {
    const jsonText = buildExportJson()
    if (!jsonText) return
    try {
      await navigator.clipboard.writeText(jsonText)
      setStatusMsg(tr('已复制当前主题 JSON'))
    } catch {
      setErrorMsg(tr('无法写入剪贴板，请改用下载 JSON。'))
    }
  }

  function downloadCurrentJson() {
    const jsonText = buildExportJson()
    if (!jsonText || !activeTheme) return
    saveBlob(new Blob([jsonText + '\n'], { type: 'application/json' }), `${activeTheme.id}.misaka-theme.json`)
    setStatusMsg(tr('已导出主题 JSON 文件'))
  }

  function renderChip(item: ThemeRecord, deletable = false) {
    const chosen = activeId === item.id && !previewing
    const colors = item.tokens[mode] || item.tokens.dark
    return (
      <div key={item.id} className="theme-chip-wrap">
        <button
          type="button"
          className="theme-chip"
          aria-pressed={chosen}
          title={item.description || item.label}
          onClick={() => selectTheme(item)}
        >
          <span
            className="swatch"
            style={{ background: colors['surface-0'], borderColor: colors['border'] }}
            aria-hidden
          >
            <span style={{ background: colors['surface-2'] }} />
            <span style={{ background: colors['accent'] }} />
            <span style={{ background: colors['text-main'] }} />
          </span>
          <span className="theme-chip-label">{item.group === 'builtin' ? tr(item.label) : item.label}</span>
          {chosen && <Check size={14} />}
        </button>
        {deletable &&
          (confirmDeleteId === item.id ? (
            <div className="theme-chip-confirm">
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => void deleteCustomTheme(item.id)}
              >
                {tr('确认删除')}
              </button>
              <button
                type="button"
                className="text-btn"
                disabled={busy}
                onClick={() => setConfirmDeleteId(null)}
              >
                {tr('取消')}
              </button>
            </div>
          ) : (
            <button
              type="button"
              className="icon theme-chip-del"
              aria-label={tr('删除 {name}').replace('{name}', item.label)}
              title={tr('删除自定义主题')}
              onClick={() => setConfirmDeleteId(item.id)}
            >
              <Trash2 size={13} />
            </button>
          ))}
      </div>
    )
  }

  const currentAnchors = draftAnchors?.[mode]

  return (
    <div className="theme-studio" aria-label={tr('主题工作室')}>
      {catalogQ.error && <p role="alert">{err(catalogQ.error)}</p>}
      {!catalogQ.data && !catalogQ.error && <p className="hint">{tr('正在加载主题预设…')}</p>}

      {catalogQ.data && (
        <>
          <div className="theme-studio-group">
            <div className="theme-studio-head">
              <strong>{tr('内置精选')}</strong>
              <button type="button" className="text-btn" onClick={resetToDefault}>
                <RotateCcw size={13} />
                {tr('恢复经典默认')}
              </button>
            </div>
            <div className="theme-chip-grid">{builtinThemes.map((t) => renderChip(t))}</div>
          </div>

          <div className="theme-studio-group">
            <div className="theme-studio-head">
              <strong>{tr('经典与阅读预设')}</strong>
              <span className="hint">{tr('离线 Oklab 色阶派生')}</span>
            </div>
            <div className="theme-chip-grid">{communityThemes.map((t) => renderChip(t))}</div>
          </div>

          {customThemes.length > 0 && (
            <div className="theme-studio-group">
              <div className="theme-studio-head">
                <strong>{tr('我的自定义主题')}</strong>
                <span className="hint">
                  {customThemes.length} / {catalogQ.data.maxCustom}
                </span>
              </div>
              <div className="theme-chip-grid">{customThemes.map((t) => renderChip(t, true))}</div>
            </div>
          )}

          <details className="theme-studio-fold">
            <summary>{tr('自定义配色与字体')}</summary>
            <div className="theme-studio-fold-body">
              <p className="hint">
                {tr('调整当前模式（{mode}）的 5 项核心锚点，系统自动派生完整界面色阶并校验 WCAG 对比度。').replace(
                  '{mode}',
                  mode === 'light' ? tr('浅色') : tr('深色'),
                )}
              </p>
              {currentAnchors && (
                <div className="theme-anchor-grid">
                  {ANCHOR_FIELDS.map(({ key, label, hexLabel }) => {
                    const value = currentAnchors[key] || currentAnchors.bg
                    const safePicker = HEX6_RE.test(value) ? value : currentAnchors.bg
                    const fieldLabel = label()
                    const fieldHexLabel = hexLabel()
                    return (
                      <div key={key} className="theme-anchor-row">
                        <span>{fieldLabel}</span>
                        <input
                          type="color"
                          aria-label={fieldLabel}
                          value={safePicker}
                          onChange={(e) => updateAnchor(key, e.target.value, true)}
                        />
                        <input
                          type="text"
                          aria-label={fieldHexLabel}
                          value={value}
                          maxLength={9}
                          spellCheck={false}
                          onChange={(e) => updateAnchor(key, e.target.value, false)}
                          onBlur={(e) => {
                            if (HEX6_RE.test(e.target.value)) {
                              void requestPreview({ ...currentAnchors, [key]: e.target.value })
                            }
                          }}
                        />
                      </div>
                    )
                  })}
                </div>
              )}

              <ContrastReadout report={previewContrast} />

              <div className="theme-font-row">
                <label>
                  {tr('界面字体')}
                  <select
                    value={draftUiFont}
                    onChange={(e) => {
                      const next = e.target.value
                      setDraftUiFont(next)
                      if (currentAnchors) void requestPreview(currentAnchors, next, draftCodeFont)
                    }}
                  >
                    <option value="system">{tr('系统默认')}</option>
                    <option value="sans">{tr('无衬线')}</option>
                    <option value="serif">{tr('衬线阅读')}</option>
                    <option value="humanist">{tr('人文无衬线')}</option>
                  </select>
                </label>
                <label>
                  {tr('代码字体')}
                  <select
                    value={draftCodeFont}
                    onChange={(e) => {
                      const next = e.target.value
                      setDraftCodeFont(next)
                      if (currentAnchors) void requestPreview(currentAnchors, draftUiFont, next)
                    }}
                  >
                    <option value="mono">{tr('等宽默认')}</option>
                    <option value="jetbrains">JetBrains Mono</option>
                    <option value="fira">Fira Code</option>
                    <option value="system-mono">{tr('系统等宽')}</option>
                  </select>
                </label>
              </div>

              <div className="theme-save-row">
                <label>
                  {tr('主题名称')}
                  <input
                    aria-label={tr('主题名称')}
                    placeholder={tr('例如：深夜书桌')}
                    maxLength={80}
                    value={draftName}
                    onChange={(e) => {
                      const next = e.target.value
                      setDraftName(next)
                      if (!slugTouched) setDraftSlug(slugifyId(next, existingIdSet))
                    }}
                  />
                </label>
                <label>
                  {tr('主题标识')}
                  <input
                    aria-label={tr('主题标识')}
                    placeholder="night-desk"
                    maxLength={64}
                    value={draftSlug}
                    onChange={(e) => {
                      setSlugTouched(true)
                      setDraftSlug(e.target.value)
                    }}
                  />
                </label>
              </div>

              <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="primary"
                  disabled={busy || !draftName.trim()}
                  onClick={() => void saveCustomTheme()}
                >
                  {tr('保存为我的主题')}
                </button>
                {previewing && (
                  <button type="button" className="secondary" disabled={busy} onClick={cancelPreview}>
                    {tr('撤销预览')}
                  </button>
                )}
              </div>
            </div>
          </details>

          <details className="theme-studio-fold">
            <summary>{tr('导入 / 导出主题')}</summary>
            <div className="theme-studio-fold-body">
              <p className="hint">
                {tr('支持导入 Misaka JSON、DeepSeek Harness 主题 JSON 及 Ghostty 配色文件（纯本地解析，限 64 KB）。')}
              </p>
              <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".json,.conf,.theme,.txt"
                  style={{ display: 'none' }}
                  onChange={async (e) => {
                    const file = e.target.files?.[0]
                    if (!file) return
                    const text = await file.text()
                    setImportFilename(file.name)
                    setImportText(text)
                    resetImportPreview()
                    e.target.value = ''
                  }}
                />
                <button
                  type="button"
                  className="secondary"
                  onClick={() => fileInputRef.current?.click()}
                >
                  <Upload size={14} />
                  {tr('选择主题文件')}
                </button>
                <button type="button" className="secondary" onClick={() => void copyCurrentJson()}>
                  <Copy size={14} />
                  {tr('复制当前主题 JSON')}
                </button>
                <button type="button" className="secondary" onClick={downloadCurrentJson}>
                  <Download size={14} />
                  {tr('下载 JSON')}
                </button>
              </div>

              <label>
                {tr('粘贴主题 JSON 或 Ghostty 配置')}
                <textarea
                  aria-label={tr('粘贴主题 JSON 或 Ghostty 配置')}
                  rows={4}
                  placeholder={'background = #1a1b26\nforeground = #c0caf5\npalette = 4=#7aa2f7'}
                  value={importText}
                  onChange={(e) => {
                    setImportFilename('')
                    setImportText(e.target.value)
                    resetImportPreview()
                  }}
                />
              </label>

              <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="secondary"
                  disabled={busy || !importText.trim()}
                  onClick={() => void runImport(true)}
                >
                  {tr('预览导入')}
                </button>
                {importPreview && (
                  <button
                    type="button"
                    className="primary"
                    disabled={busy}
                    onClick={() => void runImport(false)}
                  >
                    {tr('确认保存并启用')}
                  </button>
                )}
              </div>

              {importPreview && (
                <div className="theme-import-preview">
                  <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <span className="theme-contrast-pill ok">
                      {tr('识别格式')}：{formatLabel(importPreview.detectedFormat)}
                    </span>
                    <ContrastReadout report={importPreview.theme.contrast[mode]} />
                  </div>
                  <div className="theme-save-row">
                    <label>
                      {tr('导入名称')}
                      <input
                        value={importLabel}
                        maxLength={80}
                        onChange={(e) => setImportLabel(e.target.value)}
                      />
                    </label>
                    <label>
                      {tr('导入标识')}
                      <input
                        value={importId}
                        maxLength={64}
                        onChange={(e) => setImportId(e.target.value)}
                      />
                    </label>
                  </div>
                </div>
              )}
            </div>
          </details>

          {statusMsg && (
            <p className="hint" role="status">
              {statusMsg}
            </p>
          )}
          {errorMsg && <p role="alert">{errorMsg}</p>}
        </>
      )}
    </div>
  )
}

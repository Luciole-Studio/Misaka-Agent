import { useState } from 'react'
import { api, useGet, refresh, err } from './api'
import type { MethodChoice } from './Marketplace'
import { useWorkspaceSkills } from './useWorkspaceSkills'
import { Dialog } from './Panels'
import { copiesPath } from './desk/Copies'
import { tr, useLocale } from './locale'
type Bundle = { name: string; methods: MethodChoice[] }
function list(raw?: string): Bundle[] {
  try {
    const rows = JSON.parse(raw || '[]')
    return Array.isArray(rows)
      ? rows.filter(
          (b) =>
            typeof b?.name === 'string' &&
            Array.isArray(b.methods) &&
            b.methods.length &&
            b.methods.every((m: MethodChoice) => typeof m?.id === 'string'),
        )
      : []
  } catch {
    return []
  }
}
export function Bundles({
  w,
  initial,
  use,
  market,
  close,
  inline = false,
}: {
  w: string
  initial: MethodChoice[]
  use: (v: MethodChoice[]) => void
  market: () => void
  close: () => void
  inline?: boolean
}) {
  useLocale()
  const path = copiesPath(w),
    slot = 'bundles'
  const { catalog, installedMap, error } = useWorkspaceSkills(w)
  const current = useGet<Record<string, { value: string; revision: number }>>(path)
  const items = list(current.data?.[slot]?.value)
  const [picked, set] = useState(initial)
  const [name, type] = useState('')
  const [notice, report] = useState('')
  const [busy, wait] = useState(false)
  const choices: MethodChoice[] = []
  for (const item of catalog) {
    const ins = installedMap[item.id]
    if (ins?.enabled && (!ins.role || ins.role === '总管') && !item.requires?.length)
      choices.push({ id: item.id, title: item.title, role: '总管', version: ins.version, digest: ins.digest })
  }
  const valid =
    picked.length > 0 &&
    picked.length <= 4 &&
    picked.every((m) =>
      choices.some((c) => m.id === c.id && m.version === c.version && m.digest === c.digest),
    )
  async function save(next: Bundle[]) {
    wait(true)
    try {
      const res = await api.post<{ conflict: boolean }>(path, {
        slot,
        base: current.data?.[slot]?.revision || 0,
        value: JSON.stringify(next),
      })
      await refresh(path)
      report(res.conflict ? tr('另一窗口修改了组合，请核对后重试。') : tr('已保存本项目的方法组合。'))
    } catch (e) {
      report(err(e))
    } finally {
      wait(false)
    }
  }
  const content = (
    <>
      <p className="explain">
        {tr('按顺序应用 1–4 种已启用的文字方法。需要外部工具的方法请在研究计划中选用。')}
      </p>
      <div className="action-choices">
        {choices.map((m) => (
          <button
            key={m.id}
            disabled={picked.length >= 4 || picked.some((p) => p.id === m.id)}
            onClick={() => set([...picked, m])}
          >
            ＋ {m.title}
          </button>
        ))}
      </div>
      {error && <p role="alert">{err(error)}</p>}
      <ol>
        {picked.map((m, i) => (
          <li key={m.id}>
            {m.title} · {m.version}{' '}
            <button
              className="text-btn"
              disabled={!i}
              onClick={() => {
                const next = [...picked]
                next.splice(i, 1)
                next.splice(i - 1, 0, m)
                set(next)
              }}
            >
              ↑
            </button>
            <button className="text-btn" onClick={() => set(picked.filter((p) => p.id !== m.id))}>
              {tr('移除')}
            </button>
          </li>
        ))}
      </ol>
      {!!picked.length && !valid && <p role="alert">{tr('方法已变化，请重新选择有效版本。')}</p>}
      <div className="desk-line">
        <input
          aria-label={tr('组合名称')}
          placeholder={tr('组合名称')}
          value={name}
          maxLength={60}
          onChange={(e) => type(e.target.value)}
        />
        <button
          className="secondary"
          disabled={!valid || !name.trim() || busy || !current.data}
          onClick={() =>
            save([...items.filter((i) => i.name !== name.trim()), { name: name.trim(), methods: picked }])
          }
        >
          {items.some((i) => i.name === name.trim()) ? tr('更新组合') : tr('保存组合')}
        </button>
      </div>
      {items.map((b) => (
        <button
          className="result"
          key={b.name}
          onClick={() => {
            set(b.methods)
            type(b.name)
          }}
        >
          {b.name} · {b.methods.map((m) => m.title).join(' → ')}
        </button>
      ))}
      <p role="status">{notice}</p>
      <div className="foot">
        <button className="secondary" onClick={market}>
          {tr('插件市场')}
        </button>
        <button className="primary" disabled={!valid} onClick={() => use(picked)}>
          {tr('本次使用')}
        </button>
      </div>
    </>
  )
  return inline ? (
    <div className="drawer-stack">{content}</div>
  ) : (
    <Dialog title={tr('方法组合')} close={close}>
      {content}
    </Dialog>
  )
}

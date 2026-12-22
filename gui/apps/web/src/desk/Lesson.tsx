import { tr, useLocale } from '../locale'
import { useEffect, useRef } from 'react'
import { useCopy } from './Copies'
import type { DeskRun, PrivateNote } from './service'

const lesson = (): string[] => [
  tr('阅读第 4 页，想一想“十有其九”指的是哪些人。'),
  tr('翻到第 5 页。哪些人没有被登记？'),
  tr('分别写下个人猜想和“分母包含哪些人？”，保存私注。'),
  tr('点「请研究组考虑」，只勾选第 5 页的问题，生成计划。'),
  tr('检查交接内容和 0 次调用的标记，确认后批准计划。'),
  tr('点正文里的第 5 页引文，核对名册排除了哪些人。'),
  tr('编辑正文，补充一句带 [1:5] 的判断，保存新版本。点待核句旁的「核对这句」，核实原句后采用。'),
  tr('导出 Word，确认正文中说明了适用范围。关闭工作台再回来。'),
  tr('已找回本次练习。可以从这里带回重读，或导入自己的材料。'),
]
type Step = { step: number; run?: string; paused?: boolean }
export function useLesson() {
  const [state, set] = useCopy<Step>('lesson', { step: -1 })
  return {
    state,
    set,
    advance: (step: number, run?: string) =>
      set((current) =>
        !current.paused && current.step === step && (!run || !current.run || run === current.run)
          ? { ...current, run: run ?? current.run, step: step + 1 }
          : current,
      ),
  }
}
export function Lesson({
  guide,
  page,
  notes,
  run,
  read,
  tab,
  restart,
}: {
  guide: ReturnType<typeof useLesson>
  page: number
  notes: PrivateNote[]
  run?: DeskRun
  tab: string
  read: (page: number) => void
  restart: () => void
}) {
  useLocale()
  const { state, set, advance } = guide
  const first = useRef(state.step)
  const step = state.step
  useEffect(() => {
    if (state.paused) return
    if (step === 0 && tab === 'read' && page === 4) advance(0)
    if (step === 1 && tab === 'read' && page === 5) advance(1)
    if (step === 2 && notes.some((n) => n.page === 5 && n.text && n.question)) advance(2)
    if (!run?.practice || tab !== 'run') return
    if (
      step === 3 &&
      run.chosen.length === 1 &&
      run.chosen[0].part === 'question' &&
      run.chosen[0].page === 5
    )
      advance(3, run.id)
    if (step === 4 && run.versions.length) advance(4, run.id)
    if (step === 6 && run.adopted && run.adopted >= 2) advance(6, run.id)
    if (step === 7 && first.current === 7) advance(7, run.id)
  }, [step, run, page, tab, notes, state.paused])
  if (step < 0) return null
  const steps = lesson()
  return (
    <div className="lesson-strip">
      <div className="desk-line">
        <b>
          {tr('县志练习 ·')} {step + 1} / {steps.length}
        </b>
        <progress value={step + 1} max={steps.length} />
        <span className="grow" />
        {state.paused || step === 8 ? (
          <button
            className="text-btn"
            onClick={() => {
              set({ step: 0 })
              restart()
            }}
          >
            {tr('重新练习')}
          </button>
        ) : null}
        <button
          className="text-btn"
          onClick={() => set(step === 8 ? { step: -1 } : { ...state, paused: !state.paused })}
        >
          {tr(step === 8 ? '完成' : state.paused ? '继续练习' : '稍后继续')}
        </button>
      </div>
      {!state.paused && (
        <p>
          {steps[step]}{' '}
          {step < 2 && (
            <button className="text-btn" onClick={() => read(step + 4)}>
              {tr('打开第')} {step + 4} {tr('页')}
            </button>
          )}
        </p>
      )}
    </div>
  )
}

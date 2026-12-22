// Adapted from xinmo114514/Misaka-Agent (654dedf), UI-only functions.
export const researchStatusLabels: Record<string, string> = {
  active: '研究中',
  running: '运行中',
  executing: '执行中',
  ready: '就绪',
  todo: '等待依赖',
  queued: '排队中',
  planning: '规划中',
  awaiting_approval: '待审批',
  waiting_input: '待补充',
  synthesizing: '汇总中',
  reviewing: '审阅中',
  finalizing: '终稿中',
  stopping: '正在停止',
  stopped: '已停止',
  failed: '失败',
  error: '失败',
  done: '已完成',
  completed: '已完成',
  closed: '已结项',
  interrupted: '已中断',
  blocked: '已阻塞',
  triage: '待处理',
}
export function researchStatusTone(status: string): string {
  return ['failed', 'error'].includes(status)
    ? 'danger'
    : ['running', 'executing', 'active'].includes(status)
      ? 'active'
      : ['done', 'completed', 'closed'].includes(status)
        ? 'success'
        : [
              'stopping',
              'stopped',
              'interrupted',
              'blocked',
              'triage',
              'waiting_input',
              'awaiting_approval',
            ].includes(status)
          ? 'warning'
          : 'quiet'
}
/** One stop-facing interpretation of durable board state and the local shared attempt. */
export function researchStopPresentation(
  status: string | null | undefined,
  phase?: 'pending' | 'unconfirmed' | 'failed',
  stopRequested?: boolean,
  driving?: boolean,
): 'ready' | 'pending' | 'unconfirmed' | 'failed' | 'hidden' {
  const value = (status || '').toLowerCase()
  if (['done', 'completed', 'closed', 'cancelled', 'canceled', 'partial', 'error', 'failed'].includes(value))
    return 'hidden'
  if (value === 'stopped' && driving === false) return 'hidden'
  if (phase === 'unconfirmed' || phase === 'failed') return phase
  if (phase === 'pending') return 'pending'
  if (value === 'stopped') return 'unconfirmed' // stopped without a quiet lease has not proved rest.
  if (value === 'stopping' || (stopRequested && ['active', 'waiting_input'].includes(value))) {
    return driving === false ? 'unconfirmed' : 'pending'
  }
  return ['active', 'waiting_input'].includes(value) ? 'ready' : 'hidden'
}

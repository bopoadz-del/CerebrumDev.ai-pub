/**
 * Polls the flow engine's status endpoint (`/product/flow-status`, ruling 1)
 * while a flow build is running and renders the real-vocabulary card.
 *
 * The old `watchBuildStatus` poll runs against the legacy ledger; this panel
 * is shown only for sessions whose `generation.engine === 'flow'`, so the two
 * never read the same build.
 */
import { useEffect, useState } from 'react'
import { product } from './api/factory'
import type { FlowStatus } from './api/factory'
import { FlowBuildCard } from './flowBuildCard'

const TERMINAL = new Set(['store_green', 'not_ready', 'plan_blocked', 'held_qa', 'not_built'])

export function FlowBuildPanel({ sessionId }: { sessionId: string }) {
  const [status, setStatus] = useState<FlowStatus | null>(null)
  const [epoch, setEpoch] = useState(0)

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const tick = async () => {
      try {
        const s = await product.flowStatus(sessionId)
        if (stopped) return
        setStatus(s)
        if (!TERMINAL.has(s.outcome) && s.outcome !== 'not_started') {
          timer = setTimeout(tick, 3000)
        }
      } catch {
        if (!stopped) timer = setTimeout(tick, 5000)
      }
    }
    void tick()
    return () => {
      stopped = true
      if (timer) clearTimeout(timer)
    }
  }, [sessionId, epoch])

  if (!status) return null
  const live = !TERMINAL.has(status.outcome) && status.outcome !== 'not_started'
  return (
    <div data-testid="flow-build-panel">
      <FlowBuildCard status={status} />
      {live && (
        <button type="button" className="ghost" onClick={() => setEpoch((n) => n + 1)}>
          Refresh status
        </button>
      )}
    </div>
  )
}

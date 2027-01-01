/**
 * Your Platforms, for a flow build: the same panel layout as the runner
 * build, read from the flow engine's status (``/product/flow-status``)
 * through the same record mapping the Floor uses (``flowToBuild``).
 *
 * It shows the product name, the state word, the level, the Store gate's
 * result and the download, which is live once the server lists it (the run is
 * store green) and says its reason until then. The runner's level-grade strip and
 * suggested checks are not drawn: the flow has a level and a gate with its
 * own checks, not the runner's three gates, and no foreman. Every word comes
 * from flowStepNames.json.
 */
import { useEffect, useState } from 'react'
import { downloadProductPackage, product, type FlowStatus } from './api/factory'
import { humanError } from './actionResult'
import { BUSY_LABEL } from './buildActions'
import { buildFace } from './buildCard'
import { readyLevel } from './stepNames'
import { FLOW_NAMES, flowActions, flowEnded, flowToBuild } from './flowRecord'
import { flowFaceWords, FLOW_PRESSES } from './flowBuildPanel'
import { FLOW_WORDS, type FlowWords } from './flowStepNames'

const POLL_MS = 4000

export function FlowPlatformCard({
  sessionId,
  seed,
  fallbackTitle,
  words = FLOW_WORDS,
}: {
  sessionId: string
  /** GET /product's ``generation.build`` for a flow session: the same status, read once. */
  seed?: FlowStatus | null
  fallbackTitle: string
  words?: FlowWords
}) {
  const [status, setStatus] = useState<FlowStatus | null>(seed ?? null)
  const [packing, setPacking] = useState(false)
  const [said, setSaid] = useState<string | null>(null)
  const takeDownload = async () => {
    setPacking(true)
    setSaid(null)
    try {
      await downloadProductPackage(sessionId)
      setSaid(words.action_results.download_platform)
    } catch (e) {
      setSaid(humanError(e, words.action_results.download_failed))
    } finally {
      setPacking(false)
    }
  }
  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const tick = async () => {
      try {
        const s = await product.flowStatus(sessionId)
        if (stopped) return
        setStatus(s)
        if (!flowEnded(s) && s.outcome !== 'not_started') timer = setTimeout(tick, POLL_MS)
      } catch {
        if (!stopped) timer = setTimeout(tick, POLL_MS)
      }
    }
    void tick()
    return () => {
      stopped = true
      if (timer) clearTimeout(timer)
    }
  }, [sessionId])

  const build = flowToBuild(status, words)
  const p = words.platforms
  const face = buildFace(build, flowFaceWords(words), FLOW_NAMES)
  const stateWord =
    build?.state === 'succeeded' ? p.ready : build?.state === 'failed' ? p.stopped : p.building
  const level = readyLevel(status?.level, status?.label?.blocked)
  const gateState = status?.gate?.status ? (p.gate_states as Record<string, string>)[status.gate.status] : null
  const download = flowActions({ status, presses: FLOW_PRESSES }, words).bar.find((a) => a.id === 'download_platform')
  return (
    <div className="panel" data-testid="platforms-flow-panel">
      <h3 data-testid="platforms-product-title">{status?.product_name || fallbackTitle}</h3>
      <span
        className={'status-pill' + (build?.state === 'failed' ? ' status-pill-failed' : '')}
        data-testid="platforms-flow-state"
      >
        {stateWord}
      </span>
      {face.sentence ? (
        <p className="bp-summary" data-testid="platforms-flow-sentence">
          {face.sentence}
        </p>
      ) : null}
      <dl className="kv">
        {level ? (
          <>
            <dt>{p.level_label}</dt>
            <dd data-testid="platforms-flow-level">{level}</dd>
          </>
        ) : null}
        {gateState ? (
          <>
            <dt>{p.gate_label}</dt>
            <dd data-testid="platforms-flow-gate">{gateState}</dd>
          </>
        ) : null}
      </dl>
      {download ? (
        download.href && !download.disabled ? (
          <a className="button" href={download.href} data-testid="platforms-flow-download">
            {download.label}
          </a>
        ) : (
          <>
            <button
              type="button"
              disabled={Boolean(download.disabled) || packing}
              aria-disabled={Boolean(download.disabled) || packing}
              onClick={() => void takeDownload()}
              data-testid="platforms-flow-download"
            >
              {packing ? BUSY_LABEL.download_platform : download.label}
            </button>
            {said ? (
              <p className="dim" role="status" data-testid="platforms-flow-download-said">
                {said}
              </p>
            ) : null}
            {download.disabled ? (
              <p className="dim" data-testid="platforms-flow-download-reason">
                {download.disabled}
              </p>
            ) : null}
          </>
        )
      ) : null}
    </div>
  )
}

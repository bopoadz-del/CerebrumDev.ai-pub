/**
 * The flow build on the Floor, drawn with the build screen's own components.
 *
 * It polls the flow engine's status (``/product/flow-status``) until the run
 * ends (the server sends a stop record, or the run is store green), maps it
 * onto the build screen's record (``flowToBuild``) and draws the SAME card the
 * runner build gets: the state line and its sentence, the step line with the
 * review count, the running line with its timers, the grader findings,
 * Technical detail, and the action bar with its confirm sheet. Names and
 * sentences come from flowStepNames.json.
 *
 * Presses go only to routes the flow has: a fresh start from the stored chat
 * brief (``POST flow/start``), one status read, the finished platform's zip
 * (``GET product/package``), and the local error report.
 * An action whose route does not exist yet is drawn disabled with its reason;
 * no old typed chat action is ever sent for a flow build.
 */
import { useCallback, useEffect, useRef, useState, type Ref } from 'react'
import { createPortal } from 'react-dom'
import { downloadProductPackage, product } from './api/factory'
import type { BuildStatus, FlowQuality, FlowStatus } from './api/factory'
import { ActionBar } from './actionBar'
import type { ActionId } from './buildActions'
import { humanError, type ActionOutcome } from './actionResult'
import { BuildCard, RunningLine, errorReport, type FaceWords } from './buildCard'
import { withClientStall } from './buildProgress'
import { Stepper } from './stepper'
import { levelWord } from './stepNames'
import { FlowOrderCard } from './flowBlueprint'
import { FLOW_NAMES, flowActions, flowEnded, flowToBuild } from './flowRecord'
import { FLOW_REVIEW_STEP, FLOW_WORDS, fill, type FlowWords } from './flowStepNames'

/** The actions this page carries out for a flow build: each has a flow route (or is local). */
export const FLOW_PRESSES: ReadonlySet<ActionId> = new Set<ActionId>([
  'start_over',
  'check_again',
  'copy_report',
  'stop',
  'try_again',
  'download_platform',
  'download_copy',
])

const POLL_MS = 3000
/** How long after a failed read (the server restarting) the same read is made again. */
export const RETRY_MS = 5000

/** The face sentences of the flow build, from the table. */
export function flowFaceWords(words: FlowWords = FLOW_WORDS): FaceWords {
  return {
    starting: words.faces.starting,
    building: words.faces.building,
    fixRound: words.faces.fix_round,
    lastRetry: words.faces.last_retry,
  }
}

/** Machine detail for Technical detail: plan findings, hold reasons, gate checks, receipts. */
export function FlowDetail({ status, words = FLOW_WORDS }: { status: FlowStatus; words?: FlowWords }) {
  const d = words.detail
  const findings = status.plan_review?.findings ?? []
  const advice = status.plan_review?.advice ?? []
  const hold = status.hold_reasons ?? []
  const notes = status.qa_findings?.notes ?? []
  const built = status.build_reasons ?? []
  const checks = status.gate?.checks ?? []
  const receipt = status.build_receipt
  const saved = status.saved
  const boot = status.boot
  const unreadable = status.unreadable ?? []
  const quality = status.quality
  const codes = status.stop?.technical?.reason_chain ?? []
  if (
    !codes.length &&
    !findings.length &&
    !advice.length &&
    !hold.length &&
    !notes.length &&
    !quality &&
    !built.length &&
    !checks.length &&
    !receipt &&
    !saved &&
    !boot &&
    !unreadable.length
  ) {
    return null
  }
  return (
    <div data-testid="flow-tech-detail">
      {codes.length > 0 && (
        <p className="tech-line" data-testid="flow-stop-codes">
          {codes.join(' · ')}
        </p>
      )}
      {findings.length > 0 && (
        <>
          <p className="tech-label">{d.plan_findings}</p>
          <ol className="tech-list" data-testid="flow-plan-findings">
            {findings.map((f, i) => (
              <li key={i}>
                {f.round} [{f.check}] {f.section}: {f.says}
              </li>
            ))}
          </ol>
        </>
      )}
      {advice.length > 0 && (
        <>
          <p className="tech-label">{d.plan_advice}</p>
          <ol className="tech-list" data-testid="flow-plan-advice">
            {advice.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ol>
        </>
      )}
      {hold.length > 0 && (
        <>
          <p className="tech-label">{d.hold_reasons}</p>
          <ol className="tech-list" data-testid="flow-hold-reasons">
            {hold.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ol>
        </>
      )}
      {quality && <FlowTried quality={quality} words={words} />}
      {notes.length > 0 && (
        <>
          <p className="tech-label">{d.grader_notes}</p>
          <ol className="tech-list" data-testid="flow-grader-notes">
            {notes.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ol>
        </>
      )}
      {built.length > 0 && (
        <>
          <p className="tech-label">{d.build_reasons}</p>
          <ol className="tech-list" data-testid="flow-build-reasons">
            {built.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ol>
        </>
      )}
      {checks.length > 0 && (
        <>
          <p className="tech-label">{d.gate}</p>
          <ol className="tech-list" data-testid="flow-gate-checks">
            {checks.map((c) => (
              <li key={c.check} data-state={c.state}>
                {c.check}: {c.state}
                {(c.reasons ?? []).length ? ` — ${(c.reasons ?? []).join('; ')}` : ''}
              </li>
            ))}
          </ol>
        </>
      )}
      {saved && (
        <p className="tech-line" data-testid="flow-saved">
          {saved.saved ? d.saved : d.not_saved}: {saved.saved ? saved.url : saved.why}
        </p>
      )}
      {receipt && (
        <p className="tech-line" data-testid="flow-build-receipt">
          {d.build_receipt}: {receipt.status} {receipt.round} {receipt.files_written}
          {receipt.manifest_missing.length ? ` — ${receipt.manifest_missing.join(', ')}` : ''}
        </p>
      )}
      {boot && (
        <p className="tech-line" data-testid="flow-boot">
          {d.boot}: {String(boot.booted)} ({boot.host}) {boot.health}
        </p>
      )}
      {unreadable.length > 0 && (
        <p className="tech-line" data-testid="flow-unreadable">
          {d.unreadable}: {unreadable.join(', ')}
        </p>
      )}
    </div>
  )
}

/** What was tried of the product, how long it took, and what nobody tried: the safety rules come first. */
export function FlowTried({ quality, words = FLOW_WORDS }: { quality: FlowQuality; words?: FlowWords }) {
  const d = words.detail
  const kinds = ['routes', 'stories', 'sent_at_once'] as const
  return (
    <div data-testid="flow-quality">
      <p className="tech-label">{d.quality}</p>
      <ul className="tech-list" data-testid="flow-tried">
        {kinds.map((kind) => (
          <li key={kind}>
            {d.quality_kinds[kind]}: {fill(d.quality_counts, quality[kind])}
          </li>
        ))}
        {quality.seconds !== null && quality.limit_s !== null && (
          <li>{fill(d.quality_time, { seconds: quality.seconds, limit: quality.limit_s })}</li>
        )}
      </ul>
      {quality.untried.length > 0 && (
        <>
          <p className="tech-label">
            {d.quality_untried} ({quality.untried.length})
          </p>
          {!quality.safety_named && <p className="tech-line">{d.quality_safety_unnamed}</p>}
          <ol className="tech-list" data-testid="flow-untried">
            {quality.untried.map((one) => (
              <li key={one.id} data-safety={one.safety}>
                {one.safety && <strong>{d.quality_safety}: </strong>}
                {one.line} ({one.why})
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  )
}

/** What the finished platform may be called, and all that was not proven of it. */
export function FlowReady({
  status,
  words = FLOW_WORDS,
  onAccept,
}: {
  status: FlowStatus
  words?: FlowWords
  /** Takes one untried safety rule as it is; resolves to what went wrong, or null. */
  onAccept?: (id: string) => Promise<string | null>
}) {
  const [asked, setAsked] = useState<string | null>(null)
  const [wrong, setWrong] = useState<string | null>(null)
  const label = status.label
  if (!label) return <>{words.faces.ready}</>
  const blocked = label.blocked ?? []
  const accept = async (id: string) => {
    if (!onAccept) return
    setAsked(id)
    setWrong(await onAccept(id))
    setAsked(null)
  }
  return (
    <>
      {words.faces.ready}{' '}
      <span data-testid="flow-label">
        <strong>{label.text}</strong>
        {blocked.length > 0 && (
          <span role="list" data-testid="flow-blocked">
            {blocked.map((one) => (
              <span role="listitem" key={one.id} style={{ display: 'block' }}>
                • {one.line}
                {one.why ? ` (${one.why})` : ''}{' '}
                {onAccept && (
                  <button type="button" disabled={asked !== null} onClick={() => void accept(one.id)}>
                    {words.detail.accept_untried}
                  </button>
                )}
              </span>
            ))}
          </span>
        )}
        {wrong && <span role="alert">{wrong}</span>}
        {blocked.length > 0 && label.not_proven.length > 0 && <span>{words.detail.also_not_proven}</span>}
        {label.not_proven.length > 0 && (
          <span role="list">
            {label.not_proven.map((line) => (
              <span role="listitem" key={line} style={{ display: 'block' }}>
                • {line}
              </span>
            ))}
          </span>
        )}{' '}
        ({label.inspected})
      </span>
    </>
  )
}

export function FlowBuildPanel({
  sessionId,
  productTitle,
  cardRef,
  wide = true,
  barSlot,
  accessPaused = false,
  busy = false,
  startedHere = false,
  onStatus,
  onRestarted,
  words = FLOW_WORDS,
}: {
  sessionId: string
  productTitle?: string | null
  cardRef?: Ref<HTMLDivElement>
  /** From 768px the actions sit inside the card; on phones in ``barSlot``. */
  wide?: boolean
  /** Where the phone action bar goes (pinned above the composer). */
  barSlot?: HTMLElement | null
  accessPaused?: boolean
  busy?: boolean
  /** This page started the build just now: a first ``not_started`` read is the
   *  server catching up, so the poll goes on through it. */
  startedHere?: boolean
  /** Every read, as the server sent it and as the build screen reads it. */
  onStatus?: (status: FlowStatus, build: BuildStatus | null) => void
  /** A fresh start was accepted: the saved design changed. */
  onRestarted?: () => void
  words?: FlowWords
}) {
  const [status, setStatus] = useState<FlowStatus | null>(null)
  const [epoch, setEpoch] = useState(0)
  const [nowMs, setNowMs] = useState(() => Date.now())
  const [pending, setPending] = useState<ActionId | null>(null)
  const [outcome, setOutcome] = useState<ActionOutcome | null>(null)
  const onStatusRef = useRef(onStatus)
  onStatusRef.current = onStatus
  const face = flowFaceWords(words)

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const tick = async () => {
      try {
        const s = await product.flowStatus(sessionId)
        if (stopped) return
        setStatus(s)
        onStatusRef.current?.(s, flowToBuild(s, words))
        const waiting = s.outcome === 'not_started' ? startedHere : !flowEnded(s)
        if (waiting) timer = setTimeout(tick, POLL_MS)
      } catch {
        if (!stopped) timer = setTimeout(tick, RETRY_MS)
      }
    }
    void tick()
    return () => {
      stopped = true
      if (timer) clearTimeout(timer)
    }
  }, [sessionId, epoch, startedHere, words])

  const adapted = flowToBuild(status, words)
  const build = adapted?.state === 'building' ? withClientStall(adapted, nowMs) : adapted
  const building = build?.state === 'building'

  useEffect(() => {
    if (!building) return
    const id = window.setInterval(() => setNowMs(Date.now()), 5000)
    return () => window.clearInterval(id)
  }, [building])

  const results = words.action_results
  const pressOf = useCallback(
    async (id: ActionId): Promise<ActionOutcome | null> => {
      if (id === 'start_over') {
        if (!status?.chat_brief) return null
        try {
          await product.flowStart(sessionId, status.chat_brief as Record<string, unknown>)
          onRestarted?.()
          setEpoch((n) => n + 1)
          return { tone: 'done', text: results.start_over, next: null }
        } catch (e) {
          return { tone: 'error', text: humanError(e, results.failed), next: null }
        }
      }
      if (id === 'stop' || id === 'try_again') {
        // Stop writes the owner's stop (coder-control); Try again picks the run
        // up at the step that stopped (flow/try-again). Either way the status
        // is read again, so the card follows the server.
        try {
          if (id === 'stop') await product.coderControl(sessionId, 'stop')
          else await product.flowTryAgain(sessionId)
          setEpoch((n) => n + 1)
          return { tone: 'done', text: results[id], next: null }
        } catch (e) {
          return { tone: 'error', text: humanError(e, results.failed), next: null }
        }
      }
      if (id === 'check_again') {
        try {
          const s = await product.flowStatus(sessionId)
          setStatus(s)
          onStatusRef.current?.(s, flowToBuild(s, words))
          setEpoch((n) => n + 1)
          return { tone: 'done', text: results.check_again, next: null }
        } catch (e) {
          return { tone: 'error', text: humanError(e, results.failed), next: null }
        }
      }
      if (id === 'download_platform' || id === 'download_copy') {
        try {
          await (id === 'download_copy' ? downloadProductPackage(sessionId, { asIs: true }) : downloadProductPackage(sessionId))
          return { tone: 'done', text: results.download_platform, next: null }
        } catch (e) {
          return { tone: 'error', text: humanError(e, results.download_failed), next: null }
        }
      }
      if (id === 'copy_report') {
        try {
          if (!navigator.clipboard?.writeText) throw new Error('no clipboard')
          await navigator.clipboard.writeText(errorReport(build, { sessionId, productTitle, words: face, names: FLOW_NAMES }))
          return { tone: 'done', text: results.copy_report, next: null }
        } catch {
          return { tone: 'error', text: results.copy_failed, next: null }
        }
      }
      return null
    },
    [build, face, onRestarted, productTitle, results, sessionId, status, words],
  )

  async function acceptUntried(id: string): Promise<string | null> {
    try {
      await product.flowAcceptUntried(sessionId, id)
      setEpoch((n) => n + 1)
      return null
    } catch (e) {
      return humanError(e, words.detail.accept_failed)
    }
  }

  async function runAction(id: ActionId) {
    if (pending || !FLOW_PRESSES.has(id)) return
    setOutcome(null)
    setPending(id)
    try {
      setOutcome(await pressOf(id))
    } finally {
      setPending(null)
    }
  }

  if (!status || !build) return null
  const plan = flowActions({ status, presses: FLOW_PRESSES, accessPaused, busy, pending }, words)
  const bar = (
    <ActionBar
      plan={plan}
      placement={wide ? 'card' : 'bar'}
      onRun={(id) => void runAction(id)}
      outcome={outcome}
      onDismiss={() => setOutcome(null)}
    />
  )
  const succeeded = build.state === 'succeeded'
  // A level is named beside Ready only when no safety rule still keeps the product from being called by it.
  const level = (status.label?.blocked ?? []).length > 0 ? null : levelWord(status.level)
  const title = status.product_name || productTitle
  return (
    <div data-testid="flow-build-panel">
      {status.order ? <FlowOrderCard order={status.order} words={words} /> : null}
      <BuildCard
        cardRef={cardRef}
        build={build}
        sessionId={sessionId}
        productTitle={title}
        words={face}
        names={FLOW_NAMES}
        title={
          succeeded ? (
            <>
              {level ? (
                <span className="build-state-level" data-testid="floor-ready-level">
                  {' — '}
                  {level}
                </span>
              ) : null}{' '}
              <span className="build-state-product" data-testid="floor-product-title">
                {title}
              </span>
            </>
          ) : undefined
        }
        note={succeeded ? <FlowReady status={status} words={words} onAccept={accessPaused ? undefined : acceptUntried} /> : undefined}
        actions={wide ? bar : undefined}
        steps={
          <>
            <Stepper build={build} names={FLOW_NAMES} reviewStepId={FLOW_REVIEW_STEP} />
            {building && <RunningLine build={build} nowMs={nowMs} names={FLOW_NAMES} />}
          </>
        }
        detail={<FlowDetail status={status} words={words} />}
      />
      {!wide ? (barSlot ? createPortal(bar, barSlot) : bar) : null}
    </div>
  )
}

import { useEffect, useRef, useState, type ReactNode, type Ref } from 'react'
import type { BuildDecision, BuildStatus } from './api/factory'
import {
  EMPTY_RUNNING_MEMO,
  foldRunning,
  runningLine,
  runningTimers,
  stopHeadline,
  stopTone,
  type RunningMemo,
} from './buildProgress'
import { keptSentence, minutesWords, stopWords } from './stopSentence'
import type { StepName } from './stepNames'

export { keptSentence }

/**
 * The BUILD card: five slots in one order for every state.
 *
 *   1. the state line  -- an icon and a state word, coloured by the state
 *   2. one sentence    -- written here from typed facts, never from error text
 *   3. the actions     -- passed in by the Floor
 *   4. the steps       -- passed in by the Floor (the existing strip for now)
 *   5. Technical detail -- closed; the only place machine text appears
 *
 * Everything the build record carries that is not plain language -- reason
 * codes, wire ids, FAILED(...) tuples, file paths, the reference, the fix-round
 * history and the activity log -- is rendered once, inside Technical detail.
 */

export type BuildTone = 'info' | 'warning' | 'danger' | 'success' | 'neutral'

export interface BuildFace {
  tone: BuildTone
  /** The state word: Building, Stopped, Ready. */
  word: string
  /** Where the build stands, e.g. "step 3 of 5". Null when the record does not say. */
  where: string | null
  /** The one sentence, in plain words. Empty for a finished build (the Floor writes its own note). */
  sentence: string
  /** The amber line of a fix round that is running now. */
  fixRoundNow: string | null
  /** "1 fix round used (of 1)" on a stopped build that used any. */
  fixRoundsUsed: string | null
}

/**
 * The face's own sentences for a build that is starting, building or in a fix
 * round. The default is the runner's wording; the flow build passes its own
 * (flowStepNames.json ``faces``).
 */
export interface FaceWords {
  starting: string
  building: string
  fixRound: string
  /** Appended to ``fixRound`` on the last retry the budget allows. */
  lastRetry: string
}

export const RUNNER_FACE_WORDS: FaceWords = {
  starting: 'The feature list is approved. The Factory is starting the build.',
  building: 'The Factory is building your platform.',
  fixRound: 'A quality check sent work back. The Factory is fixing it now.',
  lastRetry: ' This is the last retry.',
}

type Names = Readonly<Record<string, StepName>>

/** Decision classes that send work back for another attempt inside a step. */
const FIX_ROUND_CLASSES = new Set(['REWORK', 'REGENERATE_TEST', 'REPROMPT'])

function fixRounds(build: BuildStatus): BuildDecision[] {
  return (build.decisions ?? []).filter((d) => FIX_ROUND_CLASSES.has(d.class))
}

function phaseList(build: BuildStatus): string[] {
  if (build.phases?.length) return build.phases
  return (build.phase_trail ?? []).map((row) => row.phase)
}

function completedList(build: BuildStatus): string[] {
  if (build.completed?.length) return build.completed
  return (build.phase_trail ?? []).filter((row) => row.outcome === 'passed').map((row) => row.phase)
}

/** 1-based step number of a phase id inside the run's own phase list. */
function stepOf(build: BuildStatus, phase: string | undefined | null): number | null {
  if (!phase) return null
  const i = phaseList(build).indexOf(phase)
  return i >= 0 ? i + 1 : null
}

/** The step a stopped build stopped at, 1-based, from the run's own phase list. */
export function stoppedAt(build: BuildStatus): number | null {
  const fromRecord = build.stop?.step_index
  if (typeof fromRecord === 'number' && fromRecord > 0) return fromRecord
  return stepOf(build, build.failure?.location || build.failure?.phase || build.current_phase?.id)
}

function stepTotal(build: BuildStatus): number | null {
  const n = build.phase_total ?? (phaseList(build).length || null)
  return typeof n === 'number' && n > 0 ? n : null
}

/** Finished steps, counted from the run's own completed list. */
function stepsKept(build: BuildStatus): number {
  const phases = phaseList(build)
  const done = new Set(completedList(build))
  if (phases.length === 0) return done.size
  let n = 0
  for (const p of phases) {
    if (!done.has(p)) break
    n += 1
  }
  return n
}

/** The card's colour for each kind of stop: a stop you asked for is neutral,
 *  a check that did not pass is red, our side and not-found are amber. */
const STOP_TONE: Record<string, BuildTone> = {
  user_stopped: 'neutral',
  check_failed: 'danger',
  no_progress: 'danger',
  time_ran_out: 'warning',
  service_interrupted: 'warning',
  nothing_produced: 'warning',
  not_found: 'warning',
}

/** The face of a build the server described with its stop record. */
function recordFace(build: BuildStatus, names?: Names): BuildFace {
  const stop = build.stop ?? { kind: 'not_found' }
  const words = stopWords(stop, { quietS: build.last_event_age_s ?? null, names })
  return {
    tone: STOP_TONE[stop.kind] ?? 'danger',
    word: words.word,
    where: words.where,
    sentence: words.sentence,
    fixRoundNow: null,
    fixRoundsUsed: build.state === 'not_found' ? null : fixRoundsUsedLine(build),
  }
}

function fixRoundsUsedLine(build: BuildStatus): string | null {
  const rounds = fixRounds(build)
  if (rounds.length === 0) return null
  const budget = rounds[rounds.length - 1].gate_budget
  const used = `${rounds.length} fix round${rounds.length === 1 ? '' : 's'} used`
  return typeof budget === 'number' && budget > 0 ? `${used} (of ${budget})` : used
}

export function buildFace(
  build: BuildStatus | null,
  words: FaceWords = RUNNER_FACE_WORDS,
  names?: Names,
): BuildFace {
  const total = build ? stepTotal(build) : null
  if (!build || build.state === 'not_started' || build.state === 'waiting' || build.state === 'unknown') {
    return {
      tone: 'info',
      word: 'Building',
      where: null,
      sentence: words.starting,
      fixRoundNow: null,
      fixRoundsUsed: null,
    }
  }
  if (build.state === 'succeeded') {
    return { tone: 'success', word: 'Ready', where: null, sentence: '', fixRoundNow: null, fixRoundsUsed: null }
  }
  if (build.state === 'not_found' || ((build.state === 'failed' || build.state === 'stalled') && build.stop)) {
    return recordFace(build, names)
  }
  if (build.state === 'failed' || build.state === 'stalled') {
    const at = stoppedAt(build)
    const where = at && total ? `step ${at} of ${total}` : null
    const kept = keptSentence(stepsKept(build))
    let why: string
    // A stop the record classified (failure.kind / title / summary, typed
    // by the server) is named by that class: a timeout reads as a timeout,
    // and a stop no check judged is amber, not red.
    const failure = build.failure
    const classified = Boolean(failure?.kind && failure.title)
    if (build.coder_control === 'stop') {
      why = at ? `You stopped this build at step ${at}.` : 'You stopped this build.'
    } else if (build.state === 'stalled') {
      why =
        typeof build.last_event_age_s === 'number'
          ? `No update from the build for ${minutesWords(build.last_event_age_s)}.`
          : 'No update from the build for a long time.'
    } else if (classified) {
      // The class only: the stage's name and the server's longer summary are
      // in Technical detail; the state line already says the step.
      why = `This step ${failure?.title}.`
    } else {
      why = 'The build stopped before it finished.'
    }
    return {
      tone: classified && stopTone(failure) === 'halted' ? 'warning' : 'danger',
      word: 'Stopped',
      where,
      sentence: `${why} ${kept}`,
      fixRoundNow: null,
      fixRoundsUsed: fixRoundsUsedLine(build),
    }
  }
  // building
  const at = build.phase_index ?? stepOf(build, build.current_phase?.id)
  const where = at && total ? `step ${at} of ${total}` : null
  let fixRoundNow: string | null = null
  if (build.failure) {
    const rounds = fixRounds(build)
    const last = rounds[rounds.length - 1]
    const lastRetry = last && last.gate_budget > 0 && last.round_gate >= last.gate_budget
    fixRoundNow = words.fixRound + (lastRetry ? words.lastRetry : '')
  }
  return {
    tone: fixRoundNow ? 'warning' : 'info',
    word: 'Building',
    where,
    sentence: words.building,
    fixRoundNow,
    fixRoundsUsed: null,
  }
}

/** The raw technical message, once: the FAILED tuple, else the detail, else the reason code. */
export function rawMessage(build: BuildStatus | null): string | null {
  if (!build) return null
  if (build.state !== 'failed' && build.state !== 'stalled' && !build.failure) return null
  return build.failed_label || build.detail || build.failure?.reason || build.stop?.technical?.message || null
}

export function errorReport(
  build: BuildStatus | null,
  ctx: { sessionId: string; productTitle?: string | null; words?: FaceWords; names?: Names },
): string {
  const face = buildFace(build, ctx.words, ctx.names)
  const lines = [
    `Session: ${ctx.sessionId}`,
    ctx.productTitle ? `Product: ${ctx.productTitle}` : null,
    `State: ${face.word}${face.where ? ` at ${face.where}` : ''}`,
    face.sentence ? `What happened: ${face.sentence}` : null,
    build?.failure?.location || build?.failure?.phase
      ? `Step id: ${build?.failure?.location || build?.failure?.phase}`
      : null,
    build?.failure?.code || build?.stop?.technical?.code
      ? `Reason code: ${build?.failure?.code || build?.stop?.technical?.code}`
      : null,
    build?.failure?.ref || build?.stop?.technical?.reference
      ? `Reference: ${build?.failure?.ref || build?.stop?.technical?.reference}`
      : null,
    rawMessage(build) ? `Technical message: ${rawMessage(build)}` : null,
  ]
  return lines.filter((l): l is string => Boolean(l)).join('\n')
}

type CopyState = 'idle' | 'copied' | 'failed'

function CopyErrorReport({ text }: { text: string }) {
  const [state, setState] = useState<CopyState>('idle')
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current)
  }, [])
  async function copy() {
    try {
      if (!navigator.clipboard?.writeText) throw new Error('no clipboard')
      await navigator.clipboard.writeText(text)
      setState('copied')
    } catch {
      setState('failed')
    }
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setState('idle'), 4000)
  }
  return (
    <div className="tech-copy">
      <button type="button" className="ghost" data-testid="floor-copy-error-report" onClick={() => void copy()}>
        Copy error report
      </button>
      <span className="tech-copy-result" role="status" aria-live="polite" data-testid="floor-copy-result">
        {state === 'copied' ? 'Copied' : state === 'failed' ? 'Could not copy. Select the text above instead.' : ''}
      </span>
    </div>
  )
}

function roundText(d: BuildDecision): string {
  const round = d.round_gate ? `round ${d.round_gate}/${d.gate_budget}` : ''
  const ceiling = d.round_build ? ` (build ${d.round_build}/${d.build_ceiling})` : ''
  return `${d.class} ${d.gate} ${round}${ceiling} — ${d.check}${d.finding ? `: ${d.finding}` : ''}`
}

/** Rows the card face shows; the rest are counted and kept in Technical detail. */
export const FACE_FINDINGS = 6

/**
 * What the grader asked for, on the card face: the server's headline and one
 * plain line per finding (what, and the feature or step in plain words). Shown only when
 * the grader sent work back or did not pass the build; every word comes from
 * the build status, none is written here per case.
 */
export function GraderFindings({ build }: { build: BuildStatus | null }) {
  const grader = build?.grader
  const rows = grader?.findings ?? []
  if (!grader || !grader.headline || rows.length === 0) return null
  const shown = rows.slice(0, FACE_FINDINGS)
  const more = rows.length - shown.length
  return (
    <div className="grader-findings" data-testid="floor-grader-findings" data-state={grader.state}>
      <p className="grader-findings-headline">{grader.headline}</p>
      <ul className="grader-findings-list">
        {shown.map((row, i) => (
          <li key={i} data-testid="floor-grader-finding" data-owner={row.owner}>
            {row.what}
            {row.place ? (
              <>
                {' '}
                <span className="grader-findings-where">({row.place})</span>
              </>
            ) : null}
          </li>
        ))}
      </ul>
      {more > 0 ? (
        <p className="grader-findings-more" data-testid="floor-grader-findings-more">
          {more} more in Technical detail.
        </p>
      ) : null}
    </div>
  )
}

export function TechnicalDetail({
  build,
  sessionId,
  productTitle,
  extra,
  note,
  words,
  names,
}: {
  build: BuildStatus | null
  sessionId: string
  productTitle?: string | null
  /** The face's sentences and step names for the copied report (default: the runner's). */
  words?: FaceWords
  names?: Names
  /** A short plain note shown on the closed row (the fix rounds used). */
  note?: string | null
  /** Machine chips the Floor moves off the face (gate ids, the level's stop gate). */
  extra?: ReactNode
}) {
  if (!build) return null
  const failure = build.failure
  const stopped = build.state === 'failed' || build.state === 'stalled'
  const reference = failure?.ref || build.stop?.technical?.reference || null
  const raw = rawMessage(build)
  const decisions = build.decisions ?? []
  const activity = build.activity_log ?? []
  const recovered = !failure ? build.recovered_failure : null
  const hasLog = Boolean(build.coder_log || build.coder_log_present)
  const graderRows = build.grader?.findings?.length ?? 0
  const hasAnything =
    Boolean(
      failure ||
        raw ||
        reference ||
        decisions.length ||
        activity.length ||
        recovered ||
        hasLog ||
        extra ||
        graderRows,
    )
  if (!hasAnything) return null
  return (
    <details className="tech-detail" data-testid="floor-tech-detail">
      <summary>
        <span className="tech-summary-label">Technical detail</span>
        {note ? (
          <span className="tech-summary-note" data-testid="floor-fix-rounds">
            {note}
          </span>
        ) : null}
      </summary>
      <div className="tech-body">
        {extra}
        {failure && (
          <p
            className="tech-line"
            data-testid={stopped ? 'floor-failure-line' : 'floor-rework-detail'}
          >
            {stopped ? stopHeadline(failure) : `${failure.location || failure.phase || 'Build'} sent it back`}
            {failure.summary ? ` — ${failure.summary}` : failure.code && failure.code !== raw ? ` — ${failure.code}` : ''}
          </p>
        )}
        {raw && (
          <p className="tech-line" data-testid={build.failed_label ? 'floor-failed-label' : 'floor-raw-message'}>
            {raw}
          </p>
        )}
        {reference && (
          <p className="tech-line" data-testid="floor-failure-ref">
            Reference <code>{reference}</code>
          </p>
        )}
        {(build.grader?.findings ?? []).length > 0 && (
          <>
            <p className="tech-label">Quality check findings</p>
            <ol className="tech-list" data-testid="floor-grader-findings-raw">
              {(build.grader?.findings ?? []).map((row, i) => (
                <li key={i}>
                  {row.rule} ({row.owner || 'owner not recorded'}) at {row.where}: {row.quote}
                </li>
              ))}
            </ol>
          </>
        )}
        {decisions.length > 0 && (
          <>
            <p className="tech-label">History</p>
            <ol className="tech-list" data-testid="floor-decisions">
              {decisions.map((d, i) => (
                <li key={i} data-testid="floor-decision" data-class={d.class}>
                  {roundText(d)}
                </li>
              ))}
            </ol>
          </>
        )}
        {recovered && (
          <p className="tech-line" data-testid="floor-recovered-line">
            Recovered in rework — {recovered.location || recovered.phase || 'a phase'} failed once (
            {recovered.reason || 'unknown'}) and was fixed.
          </p>
        )}
        {activity.length > 0 && (
          <>
            <p className="tech-label">Activity</p>
            <ol className="tech-list" data-testid="floor-activity-log">
              {activity.map((line, i) => (
                <li key={(line.ts ?? '') + ':' + i}>
                  {line.role ? `${line.role}: ` : ''}
                  {line.text}
                </li>
              ))}
            </ol>
          </>
        )}
        {hasLog && (
          <pre className="tech-log" data-testid="floor-coder-log">
            {build.coder_log || 'Coder session starting…'}
          </pre>
        )}
      </div>
      {/* Outside the capped, scrolling body: the copy action is reachable
          however long the record is. */}
      {(failure || raw || reference) && (
        <CopyErrorReport text={errorReport(build, { sessionId, productTitle, words, names })} />
      )}
    </details>
  )
}

const TONE_ICON: Record<BuildTone, string> = {
  info: '●',
  warning: '↻',
  danger: '!',
  success: '✓',
  neutral: '■',
}

/** The card-face line for a writer pass the runner continued: which pass of
 *  how many, and the writer time used against the allowance. Only while the
 *  build runs; a stopped build's face already says why it stopped. */
export function writerPassLine(build: BuildStatus | null): string | null {
  const wp = build?.writer_pass
  if (!build || build.state !== 'building' || !wp?.continuing || !wp.pass || !wp.max_passes) return null
  const ceiling = wp.ceiling_minutes ? ` The whole build may run up to ${wp.ceiling_minutes} min.` : ''
  return (
    `Continuing in pass ${wp.pass} of ${wp.max_passes}: the last pass ran out of time while still working, ` +
    `and its files are kept. Earlier passes wrote for ${wp.writer_minutes} min.${ceiling}`
  )
}

export function BuildCard({
  build,
  sessionId,
  productTitle,
  title,
  note,
  actions,
  steps,
  detail,
  footer,
  cardRef,
  words,
  names,
}: {
  build: BuildStatus | null
  sessionId: string
  productTitle?: string | null
  /** Extra words after the state word (the finished build's title for now). */
  title?: ReactNode
  /** The sentence when the face writes none (a finished build). */
  note?: ReactNode
  actions?: ReactNode
  steps?: ReactNode
  /** Extra machine text for Technical detail. */
  detail?: ReactNode
  footer?: ReactNode
  cardRef?: Ref<HTMLDivElement>
  /** The face's sentences (default: the runner's). */
  words?: FaceWords
  /** The step-name table (default: the five-step table). */
  names?: Names
}) {
  const face = buildFace(build, words, names)
  const passLine = writerPassLine(build)
  return (
    <div
      ref={cardRef}
      className={`build-card tone-${face.tone}`}
      role="status"
      data-testid="floor-coder-takeover"
      data-tone={face.tone}
    >
      <h3 className="build-state" data-testid="floor-build-state">
        <span className="build-state-icon" aria-hidden="true">
          {TONE_ICON[face.tone]}
        </span>
        <span className="build-state-word">
          {face.word}
          {face.where ? ` at ${face.where}` : ''}
        </span>
        {title ? <span className="build-state-title">{title}</span> : null}
      </h3>
      {face.sentence ? (
        <p className="build-sentence" data-testid="floor-build-sentence">
          {face.sentence}
        </p>
      ) : note ? (
        <p className="build-sentence" data-testid="floor-build-sentence">
          {note}
        </p>
      ) : null}
      {face.fixRoundNow && (
        <p className="build-fix-round" data-testid="floor-rework-line">
          <span aria-hidden="true">↻ </span>
          {face.fixRoundNow}
        </p>
      )}
      {passLine && (
        <p className="build-fix-round" data-testid="floor-writer-pass">
          {passLine}
        </p>
      )}
      <GraderFindings build={build} />
      {actions ? <div className="build-actions-slot">{actions}</div> : null}
      {steps ? <div className="build-steps-slot" data-testid="floor-build-steps">{steps}</div> : null}
      <TechnicalDetail
        build={build}
        sessionId={sessionId}
        productTitle={productTitle}
        extra={detail}
        note={face.fixRoundsUsed}
        words={words}
        names={names}
      />
      {footer}
    </div>
  )
}

/**
 * The running build's face: one line, one whole-build bar that never moves
 * backwards, and three timers (started, last update, expected end from the
 * server's own deadline). The agent's narration stays in Technical detail.
 */
export function RunningLine({ build, nowMs, names }: { build: BuildStatus; nowMs: number; names?: Names }) {
  // Folded once per status read: a new read moves the marks, a clock tick
  // only moves the "ago" words.
  const memo = useRef<RunningMemo>(EMPTY_RUNNING_MEMO)
  memo.current = foldRunning(memo.current, build, nowMs)
  const marks = memo.current
  const line = runningLine(build, names)
  const timers = runningTimers(build, marks, nowMs)
  const percent = marks.bar == null ? null : Math.round(marks.bar * 100)
  return (
    <div className="running" data-testid="floor-running">
      <p className="running-line" data-testid="floor-running-line">
        {line}
      </p>
      {build.queued ? (
        <p className="running-queued" role="status">
          Waiting for a build slot{build.queued.position ? ` — position ${build.queued.position}` : ''}
          {build.queued.ahead ? ` (${build.queued.ahead} ahead)` : ''}
        </p>
      ) : null}
      {percent != null && (
        <div
          className="running-bar"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          aria-label="Whole build"
          data-testid="floor-running-bar"
        >
          <span style={{ width: `${percent}%` }} />
        </div>
      )}
      {timers.length > 0 && (
        <p className="running-timers" data-testid="floor-running-timers">
          {timers.map((t) => (
            <span key={t.key} data-timer={t.key}>
              {t.text}
            </span>
          ))}
        </p>
      )}
    </div>
  )
}

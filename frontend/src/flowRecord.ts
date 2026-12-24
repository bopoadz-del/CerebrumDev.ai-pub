/**
 * The flow build, read into the build screen's own record shape.
 *
 * The flow engine's status (``/product/flow-status``: the run record and the
 * facts the server reads off the engine's files) is mapped onto ``BuildStatus``
 * so the SAME components draw it: the step line, the running line, the card
 * face and its stop sentence, the grader findings, Technical detail and the
 * action bar. Only typed facts are read (step numbers, outcomes, stop kinds,
 * receipt statuses, the server's ``actions``); every sentence comes from
 * flowStepNames.json. Nothing here writes a name or a sentence of its own.
 */

import type { BuildAction, ActionId, ActionPlan, ActionStyle } from './buildActions'
import { BUSY_LABEL, START_OVER_CONFIRM, STOP_CONFIRM } from './buildActions'
import { REVIEW_GATE } from './stepNames'
import type { BuildDecision, BuildGrader, BuildStatus, FlowStatus, StopRecord } from './api/factory'
import { FLOW_STEP_NAMES, FLOW_STEP_ORDER, FLOW_WORDS, andList, fill, type FlowWords } from './flowStepNames'

/** The run is still working: neither ended by a stop record nor finished. */
export function flowRunning(status: FlowStatus | null | undefined): boolean {
  return Boolean(status && status.outcome === 'running' && !status.stop)
}

/** The run has ended (stopped or store green): polling can end. */
export function flowEnded(status: FlowStatus | null | undefined): boolean {
  return Boolean(status && (status.stop || status.outcome === 'store_green'))
}

function stepLabelOf(step: string, words: FlowWords): string {
  return (words.steps as Record<string, { label: string }>)[step]?.label ?? ''
}

/** The plain sentence of the check that stopped the run, from the table. */
function checkPlain(status: FlowStatus, words: FlowWords): string | null {
  const stop = status.stop
  if (!stop) return null
  if (stop.kind === 'plan_blocked') {
    const reasons = words.stops.plan_blocked.check as Record<string, string>
    const lead = (stop.blocked_reason && reasons[stop.blocked_reason]) || ''
    const advice = (status.restart_suggestion ?? '').trim()
    const extra = advice ? fill(words.stops.plan_blocked.advice, { advice }) : ''
    return [lead, extra].filter(Boolean).join(' ') || null
  }
  if (stop.kind === 'held_qa') return words.stops.held_qa.check
  if (stop.kind === 'not_built') {
    const advice = (status.restart_suggestion ?? '').trim()
    const extra = advice ? fill(words.stops.not_built.advice, { advice }) : ''
    return [words.stops.not_built.check, extra].filter(Boolean).join(' ')
  }
  if (stop.kind === 'not_ready') {
    const labels = words.gate_checks as Record<string, string>
    const named = (stop.failed_checks ?? []).map((c) => labels[c]).filter((l): l is string => Boolean(l))
    return named.length ? fill(words.stops.not_ready.check, { checks: andList(named, words) }) : null
  }
  return null
}

/** The stop record the card face reads, from the server's typed stop. */
export function flowStopRecord(status: FlowStatus, words: FlowWords = FLOW_WORDS): StopRecord | null {
  const stop = status.stop
  if (!stop) return null
  const entry = (words.stops as Record<string, { as: string; plain?: string }>)[stop.kind]
  const plain = entry?.plain ? fill(entry.plain, { step: stepLabelOf(stop.step, words) }) : undefined
  return {
    kind: entry?.as ?? stop.kind,
    plain,
    check_plain: checkPlain(status, words),
    step: stop.step,
    step_index: stop.step_index,
    steps_total: stop.steps_total,
    steps_done: stop.steps_done,
    fix_rounds: stop.fix_rounds,
    technical: {
      code: stop.technical?.code ?? stop.kind,
      reason_chain: stop.technical?.reason_chain ?? [stop.kind],
      message: stop.technical?.message || undefined,
    },
  }
}

/** The step-8 statuses the run record holds, oldest first. */
function qaStatuses(status: FlowStatus): string[] {
  return (status.steps ?? []).filter((s) => String(s.step) === FLOW_WORDS.review_step).map((s) => s.status)
}

/** One fix-round decision per step-8 round that sent the build back (or, for a
 *  blocked plan, per plan-review round that sent the plan back). */
function fixDecisions(status: FlowStatus): BuildDecision[] {
  const review = status.stop?.kind === 'plan_blocked' ? status.plan_review : null
  if (review) {
    return Array.from({ length: review.feedback_rounds }, (_, i) => ({
      class: 'REWORK',
      gate: status.stop?.step ?? '',
      gate_name: 'plan_review',
      round_gate: i + 1,
      gate_budget: Math.max(0, review.budget - 1),
      round_build: 0,
      build_ceiling: 0,
      check: review.decision,
      finding: '',
    }))
  }
  const budget = Math.max(0, (status.qa_budget ?? 0) - 1)
  return qaStatuses(status)
    .filter((s) => s === 'RETRY')
    .map((s, i) => ({
      class: 'REWORK',
      gate: FLOW_WORDS.review_step,
      gate_name: REVIEW_GATE,
      round_gate: i + 1,
      gate_budget: budget,
      round_build: 0,
      build_ceiling: 0,
      check: s,
      finding: '',
    }))
}

/** The Tester's and Grader's record, from the last step-8 status and its receipts. */
function flowGrader(status: FlowStatus, words: FlowWords): BuildGrader | null {
  const all = qaStatuses(status)
  const last = all[all.length - 1]
  if (!last) return null
  if (last === 'PASS') return { state: 'certified', round: qaStatuses(status).length }
  const state = last === 'HOLD' ? 'stopped' : 'sent_back'
  const rows = status.qa_findings?.rows ?? []
  return {
    state,
    round: qaStatuses(status).length,
    budget: status.qa_budget,
    headline: rows.length ? words.faces.grader_headline[state] : '',
    findings: rows.map((r) => ({
      rule: r.item_id || r.seat,
      what: r.text,
      where: r.item_id || r.seat,
      place: '',
      owner: 'writer' as const,
      quote: r.evidence,
    })),
  }
}

/**
 * The flow status as the build screen's record. Pure: the same status gives
 * the same record. ``null`` before the first read.
 */
export function flowToBuild(status: FlowStatus | null | undefined, words: FlowWords = FLOW_WORDS): BuildStatus | null {
  if (!status) return null
  const phases = [...FLOW_STEP_ORDER]
  if (status.outcome === 'not_started') return { state: 'not_started', phases, completed: [] }
  const stop = flowStopRecord(status, words)
  const done = Math.max(0, status.steps_done ?? 0)
  const state: BuildStatus['state'] = status.outcome === 'store_green' ? 'succeeded' : stop ? 'failed' : 'building'
  const at = status.running_step ?? status.stop?.step_index ?? null
  // A step 8 that sent the build back, and the build step running again: a fix round.
  const steps = status.steps ?? []
  const last = steps.length ? steps[steps.length - 1] : undefined
  const retrying = state === 'building' && String(last?.step) === words.review_step && last?.status === 'RETRY'
  const decisions = fixDecisions(status)
  return {
    state,
    phases,
    completed: phases.slice(0, Math.min(done, phases.length)),
    phases_done: done,
    phase_total: status.steps_total ?? phases.length,
    phase_index: at ?? undefined,
    current_phase: at ? { id: String(at) } : null,
    stop,
    failure: retrying && at ? { location: String(at), phase: String(at), code: last?.status } : null,
    grader: flowGrader(status, words),
    decisions,
    activity_log: status.activity_log ?? [],
    last_event_at: status.last_event_at ?? null,
    started_at: status.started_at ?? null,
    deadline: status.deadline ?? null,
    build_level: null,
  }
}

/** The step-name table the flow build draws with. */
export const FLOW_NAMES = FLOW_STEP_NAMES

/* ------------------------------ the action plan ------------------------------ */

export interface FlowActionInput {
  status: FlowStatus | null
  /** The actions this page can carry out for a flow build (it has their routes). */
  presses: ReadonlySet<ActionId>
  accessPaused?: boolean
  busy?: boolean
  pending?: ActionId | null
}

type ActionWords = { label: string; sub: string; disabled_reason: string }

/**
 * The flow build's actions, drawn by the same ActionBar as the runner build.
 *
 * An action is live only when the server lists it in ``actions`` (its route
 * exists and accepts it now) AND this page carries it out; otherwise it is
 * drawn disabled with its reason from the table. Copy error report is local
 * and always live. No old typed chat action is ever used for a flow build.
 */
export function flowActions(input: FlowActionInput, words: FlowWords = FLOW_WORDS): ActionPlan {
  const status = input.status
  const server = new Set(status?.actions ?? [])
  const table = words.actions as Record<string, ActionWords>
  const local = new Set<ActionId>(['copy_report'])
  const make = (id: ActionId, style: ActionStyle, extra: Partial<BuildAction> = {}): BuildAction => {
    const w = table[id]
    const live = local.has(id) || (server.has(id) && input.presses.has(id))
    let disabled: string | null = live ? null : w.disabled_reason
    if (disabled === null && !local.has(id) && id !== 'check_again') {
      // Paused access stops new work, never the download of a finished platform.
      if (input.accessPaused && id !== 'download_platform') disabled = words.action_busy.paused
      else if (input.busy) disabled = words.action_busy.wait
    }
    if (disabled === null && id === 'check_again' && input.busy) disabled = words.action_busy.wait
    return { id, label: w.label, sub: w.sub, style, disabled, ...extra }
  }
  let bar: BuildAction[]
  let more: BuildAction[]
  if (status?.outcome === 'store_green') {
    const link = status.artifact_link && /^https?:\/\//.test(status.artifact_link) ? status.artifact_link : null
    const download = link
      ? { ...make('download_platform', 'primary'), disabled: null, href: link }
      : make('download_platform', 'primary')
    const saved = status.saved?.saved && /^https:\/\//.test(status.saved.url ?? '') ? status.saved.url : null
    bar = saved ? [download, { ...make('open_repo', 'secondary'), disabled: null, href: saved }] : [download]
    more = [make('start_over', 'danger', { confirm: START_OVER_CONFIRM }), make('check_again', 'quiet')]
  } else if (status?.stop) {
    bar = [make('try_again', 'primary'), make('download_copy', 'secondary')]
    more = [
      make('change_answers', 'quiet'),
      make('start_over', 'danger', { confirm: START_OVER_CONFIRM }),
      make('copy_report', 'quiet'),
      make('check_again', 'quiet'),
    ]
  } else {
    bar = [make('stop', 'danger', { confirm: STOP_CONFIRM })]
    more = [make('check_again', 'quiet')]
  }
  const pending = input.pending
  const mark = (a: BuildAction): BuildAction =>
    pending && a.id === pending && !a.href ? { ...a, label: BUSY_LABEL[a.id], disabled: BUSY_LABEL[a.id] } : a
  return { bar: bar.map(mark), more: more.map(mark), accessPaused: Boolean(input.accessPaused) }
}

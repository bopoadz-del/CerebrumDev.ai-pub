/**
 * Flow status payloads in the shape GET /product/flow-status sends (the run
 * record plus backend flow_status_facts), one builder per state, each taking
 * the inputs a test varies.
 */
import type { FlowStatus, FlowStepEntry } from '../api/factory'

const PLANNED: [number, string][] = [
  [2, 'written'],
  [3, 'written'],
  [4, 'written'],
]

export function entries(ran: [number, string][]): FlowStepEntry[] {
  return ran.map(([step, status]) => ({ step, status, files: [{ file: 'f', sha256: 'a'.repeat(64) }] }))
}

const BASE: FlowStatus = {
  ok: true,
  build_id: 'b'.repeat(32),
  outcome: 'running',
  level: 'prototype',
  steps_total: 9,
  qa_budget: 2,
  actions: ['check_again'],
  chat_brief: { level: 'prototype', features: [{ text: 'take bakery orders' }] },
  product_name: 'Bakery Orders',
  unreadable: [],
  artifact_link: null,
}

export function running(step: number, opts: { lastEventAt?: string; retry?: boolean } = {}): FlowStatus {
  const ran: [number, string][] =
    step <= 4
      ? []
      : opts.retry
        ? [...PLANNED, [5, 'approved'], [6, 'written'], [7, 'BUILT'], [8, 'RETRY']]
        : [...PLANNED, [5, 'approved'], [6, 'written'], [7, 'BUILT'], [8, 'PASS']].slice(0, step - 2) as [number, string][]
  return {
    ...BASE,
    steps: entries(ran),
    running_step: step,
    steps_done: step - 1,
    started_at: '2026-12-19T09:00:00+00:00',
    last_event_at: opts.lastEventAt ?? new Date().toISOString(),
    deadline: step === 7 ? { anchor: 'STEP_STARTED', ceiling_s: 3600, deadline_in_s: 1200 } : null,
    stop: null,
    qa_findings: opts.retry
      ? {
          tester: { status: 'FAIL', reason: 'a probe failed' },
          grader: { status: 'FAIL', reason: 'an item was not met' },
          rows: [{ seat: 'grader', item_id: 'g1', text: 'orders cannot be cancelled', evidence: '' }],
        }
      : null,
  }
}

export function planBlocked(reason: 'round2_fail' | 'off_track', advice = 'Describe the bakery again.'): FlowStatus {
  const feedback = reason === 'round2_fail' ? 1 : 0
  return {
    ...BASE,
    outcome: 'plan_blocked',
    steps: entries([...PLANNED, [5, 'plan_blocked']]),
    running_step: null,
    steps_done: 4,
    blocked_reason: reason,
    restart_suggestion: advice,
    actions: ['check_again', 'start_over'],
    stop: {
      kind: 'plan_blocked',
      step: '5',
      step_index: 5,
      steps_total: 9,
      steps_done: 4,
      fix_rounds: feedback,
      blocked_reason: reason,
      failed_checks: [],
      error_class: null,
      technical: { code: 'plan_blocked', reason_chain: ['plan_blocked', reason], message: '' },
    },
    plan_review: {
      decision: 'plan_blocked',
      blocked_reason: reason,
      rounds: feedback + 1,
      budget: 2,
      feedback_rounds: feedback,
      findings: [{ round: 1, check: 'user_ask', section: 'Route map', says: 'the order page is missing' }],
    },
  }
}

export function heldQa(rows: string[]): FlowStatus {
  return {
    ...BASE,
    outcome: 'held_qa',
    steps: entries([...PLANNED, [5, 'approved'], [6, 'written'], [7, 'BUILT'], [8, 'RETRY'], [7, 'BUILT'], [8, 'HOLD']]),
    running_step: null,
    steps_done: 7,
    actions: ['check_again', 'start_over'],
    hold_reasons: rows.map((r, i) => `g${i}: ${r}`),
    qa_findings: {
      tester: { status: 'PASS', reason: '' },
      grader: { status: 'FAIL', reason: 'items not met' },
      rows: rows.map((text, i) => ({ seat: 'grader', item_id: `g${i}`, text, evidence: '' })),
    },
    stop: {
      kind: 'held_qa',
      step: '8',
      step_index: 8,
      steps_total: 9,
      steps_done: 7,
      fix_rounds: 1,
      blocked_reason: null,
      failed_checks: [],
      error_class: null,
      technical: { code: 'held_qa', reason_chain: ['held_qa'], message: '' },
    },
  }
}

/** A run whose step-7 round spent its passes without closing: ``ran`` is the steps after step 6. */
export function notBuilt(reasons: string[], restart: string, ran: [number, string][]): FlowStatus {
  return {
    ...BASE,
    outcome: 'not_built',
    steps: entries([...PLANNED, [5, 'approved'], [6, 'written'], ...ran]),
    running_step: null,
    steps_done: 6,
    restart_suggestion: restart,
    actions: ['check_again', 'start_over'],
    build_reasons: reasons,
    stop: {
      kind: 'not_built',
      step: '7',
      step_index: 7,
      steps_total: 9,
      steps_done: 6,
      fix_rounds: ran.filter(([step, st]) => step === 8 && st === 'RETRY').length,
      blocked_reason: null,
      failed_checks: [],
      build_reasons: reasons,
      error_class: null,
      technical: { code: 'not_built', reason_chain: ['not_built'], message: '' },
    },
  }
}

export function notReady(failed: string[]): FlowStatus {
  const all = ['qa_receipts', 'block_certificate', 'store_recommendations', 'environment']
  return {
    ...BASE,
    outcome: 'not_ready',
    steps: entries([...PLANNED, [5, 'approved'], [6, 'written'], [7, 'BUILT'], [8, 'PASS'], [9, 'NOT_READY']]),
    running_step: null,
    steps_done: 8,
    actions: ['check_again', 'start_over'],
    gate: {
      status: 'NOT_READY',
      checks: all.map((check) => ({ check, state: failed.includes(check) ? 'failed' : 'passed', reasons: [], advisory: [] })),
    },
    stop: {
      kind: 'not_ready',
      step: '9',
      step_index: 9,
      steps_total: 9,
      steps_done: 8,
      fix_rounds: 0,
      blocked_reason: null,
      failed_checks: failed,
      error_class: null,
      technical: { code: 'not_ready', reason_chain: ['not_ready', ...failed], message: '' },
    },
  }
}

export function storeGreen(link: string | null): FlowStatus {
  return {
    ...BASE,
    outcome: 'store_green',
    steps: entries([...PLANNED, [5, 'approved'], [6, 'written'], [7, 'BUILT'], [8, 'PASS'], [9, 'STORE_GREEN']]),
    running_step: null,
    steps_done: 9,
    actions: ['check_again', 'start_over'],
    gate: { status: 'STORE_GREEN', checks: [] },
    stop: null,
    artifact_link: link,
  }
}

export function flowError(step: number, error: string): FlowStatus {
  const ran: [number, string][] = step <= 4 ? [] : [...PLANNED, [5, 'approved'], [6, 'written']]
  return {
    ...BASE,
    steps: entries(ran),
    running_step: null,
    steps_done: step - 1,
    actions: ['check_again', 'start_over'],
    error: { error, message: 'the step raised' },
    stop: {
      kind: 'run_error',
      step: String(step),
      step_index: step,
      steps_total: 9,
      steps_done: step - 1,
      fix_rounds: 0,
      blocked_reason: null,
      failed_checks: [],
      error_class: error,
      technical: { code: 'run_error', reason_chain: ['run_error', error], message: 'the step raised' },
    },
  }
}

export const NOT_STARTED: FlowStatus = { ok: true, outcome: 'not_started' }

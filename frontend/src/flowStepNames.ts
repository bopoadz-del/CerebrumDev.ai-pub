/**
 * The flow build's names and sentences, from one table (flowStepNames.json).
 *
 * The flow engine numbers its steps 1 to 9 (step 1 is the chat; the run
 * record holds 2 to 9). The screen draws them with the same components as the
 * runner build; every name and sentence the flow build shows is read from the
 * JSON beside stepNames.json, never written in code. The runner's own
 * five-step table (stepNames.json) is not touched: its tests and the
 * backend's stage-name test pin it.
 */

import table from './flowStepNames.json'
import type { StepName } from './stepNames'

export type FlowWords = typeof table

export const FLOW_WORDS: FlowWords = table

/** The nine steps, keyed by the engine's step number as a string, in run order. */
export const FLOW_STEP_NAMES: Readonly<Record<string, StepName>> = table.steps

export const FLOW_STEP_ORDER: readonly string[] = Object.keys(FLOW_STEP_NAMES)

/** The step whose review count sits on the step line (the Tester and Grader). */
export const FLOW_REVIEW_STEP: string = table.review_step

/**
 * Every flow code the screen renames: outcomes and stop kinds, plan-block
 * reasons, Store gate check ids and gate states, and the step-8 statuses. A
 * sentence on the card face must contain none of them (the scan test reads
 * this list); they appear only inside Technical detail. A check id that is a
 * plain English word is not a code and is left out of the scan.
 */
export const FLOW_WIRE_IDS: readonly string[] = [
  ...Object.keys(table.stops),
  ...Object.keys(table.stops.plan_blocked.check),
  ...Object.keys(table.gate_checks),
  ...Object.keys(table.platforms.gate_states),
  'store_green',
  'RETRY',
  'HOLD',
].filter((id) => /[_A-Z]/.test(id)) // a plain word ("environment") is not a code

/** "a", "a and b", "a, b and c", with the joining word from the table. */
export function andList(items: string[], words: FlowWords = FLOW_WORDS): string {
  if (items.length <= 1) return items.join('')
  return `${items.slice(0, -1).join(', ')} ${words.list_and} ${items[items.length - 1]}`
}

/** A template's ``{name}`` slots filled from ``values``. */
export function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (whole, key: string) => (key in values ? String(values[key]) : whole))
}

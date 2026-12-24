/**
 * flowToBuild / flowStopRecord / flowActions: the flow status read into the
 * build screen's record. Every state with two or more inputs; every sentence
 * the record carries is checked against flowStepNames.json.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { flowActions, flowEnded, flowRunning, flowStopRecord, flowToBuild } from '../flowRecord'
import { FLOW_STEP_ORDER, FLOW_WORDS, andList, fill } from '../flowStepNames'
import { withClientStall, CLIENT_STALL_AFTER_S } from '../buildProgress'
import { STOP_CONFIRM, type ActionId } from '../buildActions'
import { flowError, heldQa, notBuilt, NOT_STARTED, notReady, planBlocked, running, storeGreen } from './flowFixtures'

const W = FLOW_WORDS
const PAGE: ReadonlySet<ActionId> = new Set<ActionId>(['start_over', 'check_again', 'copy_report'])

describe('flowToBuild: running', () => {
  it.each([
    [2, ['1']],
    [4, ['1', '2', '3']],
    [7, ['1', '2', '3', '4', '5', '6']],
  ])('step %i running: nine phases, the earlier ones done, the step current', (step, done) => {
    const b = flowToBuild(running(step))!
    expect(b.phases).toEqual(FLOW_STEP_ORDER)
    expect(b.phases).toHaveLength(9)
    expect(b.state).toBe('building')
    expect(b.completed).toEqual(done)
    expect(b.phase_index).toBe(step)
    expect(b.current_phase?.id).toBe(String(step))
    expect(b.stop).toBeNull()
    expect(b.failure).toBeNull()
  })

  it.each([
    [7, true, 1],
    [5, false, 0],
  ])('step %i retry=%s: a fix round only after step 8 sent the build back', (step, retry, rounds) => {
    const b = flowToBuild(running(step, { retry }))!
    expect(Boolean(b.failure)).toBe(retry)
    expect(b.failure?.location ?? null).toBe(retry ? '7' : null)
    expect(b.decisions).toHaveLength(rounds)
    expect(b.grader?.state ?? null).toBe(retry ? 'sent_back' : null)
    expect(b.grader?.headline ?? '').toBe(retry ? W.faces.grader_headline.sent_back : '')
  })

  it.each([
    [7, 3600],
    [2, null],
  ])('step %i carries the step-7 deadline only on step 7', (step, ceiling) => {
    const b = flowToBuild(running(step))!
    expect(b.deadline?.ceiling_s ?? null).toBe(ceiling)
    expect(b.started_at).toBe('2026-12-19T09:00:00+00:00')
  })

  it.each([
    [CLIENT_STALL_AFTER_S + 60, 'stalled'],
    [30, 'building'],
  ])('a run quiet for %i s reads as %s', (quietS, state) => {
    const now = Date.parse('2026-12-19T12:00:00Z')
    const last = new Date(now - quietS * 1000).toISOString()
    expect(withClientStall(flowToBuild(running(7, { lastEventAt: last })), now)?.state).toBe(state)
  })
})

describe('flowToBuild: ended', () => {
  it.each(['round2_fail', 'off_track'] as const)('plan_blocked %s stops at step 5 with the reason sentence', (reason) => {
    const status = planBlocked(reason)
    const b = flowToBuild(status)!
    expect(b.state).toBe('failed')
    expect(b.completed).toEqual(['1', '2', '3', '4'])
    expect(b.stop?.kind).toBe(W.stops.plan_blocked.as)
    expect(b.stop?.step_index).toBe(5)
    expect(b.stop?.check_plain).toBe(
      `${W.stops.plan_blocked.check[reason]} ${fill(W.stops.plan_blocked.advice, { advice: status.restart_suggestion! })}`,
    )
    expect(b.stop?.technical?.reason_chain).toEqual(['plan_blocked', reason])
    expect(b.decisions).toHaveLength(reason === 'round2_fail' ? 1 : 0)
  })

  it.each([[['orders cannot be cancelled']], [['no receipt printed', 'totals are wrong']]])(
    'held_qa round 2 shows each reason on the face rows (%j)',
    (rows) => {
      const b = flowToBuild(heldQa(rows))!
      expect(b.state).toBe('failed')
      expect(b.stop?.check_plain).toBe(W.stops.held_qa.check)
      expect(b.grader?.state).toBe('stopped')
      expect(b.grader?.headline).toBe(W.faces.grader_headline.stopped)
      expect(b.grader?.findings?.map((f) => f.what)).toEqual(rows)
      expect(b.decisions).toHaveLength(1)
      expect(b.stop?.steps_done).toBe(7)
    },
  )

  it.each([
    [
      ['Your test_command ["pytest"] ran once in the Factory\'s clean process and exited 4 after 1.2 seconds.'],
      'Start the build again: the Writer gets 2 new rounds.',
      [[7, 'NOT_BUILT']] as [number, string][],
    ],
    [
      ['These files of the approved plan\'s file manifest are not on disk: app/main.py.', 'close declaration not accepted: no file'],
      'Restart with the same brief.',
      [[7, 'BUILT'], [8, 'RETRY'], [7, 'NOT_BUILT']] as [number, string][],
    ],
  ])('not_built stops at step 7 with the table sentence and the server restart offer (%j)', (reasons, restart, ran) => {
    const status = notBuilt(reasons, restart, ran)
    const b = flowToBuild(status)!
    expect(b.state).toBe('failed')
    expect(flowEnded(status)).toBe(true)
    expect(flowRunning(status)).toBe(false)
    expect(b.stop?.kind).toBe(W.stops.not_built.as)
    expect(b.stop?.step).toBe('7')
    expect(b.stop?.step_index).toBe(7)
    expect(b.completed).toEqual(['1', '2', '3', '4', '5', '6'])
    expect(b.stop?.check_plain).toBe(`${W.stops.not_built.check} ${fill(W.stops.not_built.advice, { advice: restart })}`)
    expect(b.stop?.technical?.reason_chain).toEqual(['not_built'])
  })

  it.each([null, '  '])('not_built with no restart offer (%j) keeps only the table sentence', (restart) => {
    const status = { ...notBuilt(['x'], '', [[7, 'NOT_BUILT']]), restart_suggestion: restart }
    expect(flowToBuild(status)?.stop?.check_plain).toBe(W.stops.not_built.check)
  })

  it.each([[['environment']], [['qa_receipts', 'block_certificate']]])('not_ready names each failed check (%j)', (failed) => {
    const b = flowToBuild(notReady(failed))!
    const labels = failed.map((c) => (W.gate_checks as Record<string, string>)[c])
    expect(b.stop?.check_plain).toBe(fill(W.stops.not_ready.check, { checks: andList(labels) }))
    expect(b.stop?.step_index).toBe(9)
  })

  it.each([
    [3, 'CollectError'],
    [7, 'StepOutOfTurn'],
  ])('a run that raised at step %i reads as stopped, not building', (step, error) => {
    const status = flowError(step, error)
    const b = flowToBuild(status)!
    expect(b.state).toBe('failed')
    expect(flowRunning(status)).toBe(false)
    expect(flowEnded(status)).toBe(true)
    expect(b.stop?.kind).toBe('run_error')
    expect(b.stop?.plain).toBe(fill(W.stops.run_error.plain, { step: W.steps[String(step) as '3'].label }))
    expect(b.stop?.technical?.message).toBe('the step raised')
    expect(b.completed).toHaveLength(step - 1)
  })

  it.each([
    ['https://example.com/a.zip', null],
    [null, W.actions.download_platform.disabled_reason],
  ])('store_green with link %s: Ready, every step done, download %s', (link, reason) => {
    const status = storeGreen(link)
    const b = flowToBuild(status)!
    expect(b.state).toBe('succeeded')
    expect(b.completed).toEqual(FLOW_STEP_ORDER)
    expect(flowEnded(status)).toBe(true)
    const download = flowActions({ status, presses: PAGE }).bar[0]
    expect(download.id).toBe('download_platform')
    expect(download.disabled).toBe(reason)
    expect(download.href ?? null).toBe(link)
  })

  it.each([
    [{ saved: true, url: 'https://github.com/o/builds/tree/build/plt_1' }, 'https://github.com/o/builds/tree/build/plt_1'],
    [{ saved: false, why: 'BuildsPushError' }, null],
    [{ saved: true, url: 'javascript:alert(1)' }, null],
    [null, null],
  ])('a finished platform that was saved opens on GitHub beside its download (%j)', (saved, href) => {
    const plan = flowActions({ status: { ...storeGreen(null), saved }, presses: PAGE })
    expect(plan.bar[0].id).toBe('download_platform')
    expect(plan.bar.find((a) => a.id === 'open_repo')?.href ?? null).toBe(href)
  })

  it.each([false, true])('the download is live once the server lists it, access paused: %s', (accessPaused) => {
    const green = storeGreen(null)
    const status = { ...green, actions: ['check_again', 'download_platform', 'start_over'] }
    const plan = flowActions({ status, presses: new Set<ActionId>(['download_platform', 'start_over']), accessPaused })
    expect(plan.bar.map((a) => [a.id, a.disabled, a.href ?? null])).toEqual([['download_platform', null, null]])
    expect(plan.more[0].disabled).toBe(accessPaused ? W.action_busy.paused : null)
  })

  it.each([NOT_STARTED, null])('nothing started (%j) is not a build in flight', (status) => {
    expect(flowRunning(status)).toBe(false)
    expect(flowToBuild(status)?.state ?? null).toBe(status ? 'not_started' : null)
  })

  it.each([running(5), storeGreen(null)])('no stop record while running or green', (status) => {
    expect(flowStopRecord(status)).toBeNull()
  })
})

describe('flowActions', () => {
  it.each([
    [['check_again'], new Set<ActionId>(['check_again']), W.actions.stop.disabled_reason],
    [['check_again', 'stop'], new Set<ActionId>(['check_again', 'stop']), null],
  ] as const)('running, server %j: Stop is live only when listed and carried', (actions, presses, reason) => {
    const plan = flowActions({ status: { ...running(7), actions: [...actions] }, presses })
    const stop = plan.bar[0]
    expect(stop.id).toBe('stop')
    expect(stop.disabled).toBe(reason)
    expect(stop.confirm).toEqual(STOP_CONFIRM)
    expect(stop.label).toBe(W.actions.stop.label)
  })

  it.each([
    [planBlocked('off_track'), null],
    [{ ...heldQa(['x']), actions: ['check_again'] }, W.actions.start_over.disabled_reason],
  ])('stopped: Try again and Download copy wait for their routes; Start over follows the server', (status, startOver) => {
    const plan = flowActions({ status, presses: PAGE })
    expect(plan.bar.map((a) => [a.id, a.disabled])).toEqual([
      ['try_again', W.actions.try_again.disabled_reason],
      ['download_copy', W.actions.download_copy.disabled_reason],
    ])
    const more = Object.fromEntries(plan.more.map((a) => [a.id, a.disabled]))
    expect(more.change_answers).toBe(W.actions.change_answers.disabled_reason)
    expect(more.start_over).toBe(startOver)
    expect(more.copy_report).toBeNull()
    expect(more.check_again).toBeNull()
    expect(plan.bar.filter((a) => a.style === 'primary')).toHaveLength(1)
  })

  it.each([
    [{ accessPaused: true }, W.action_busy.paused],
    [{ busy: true }, W.action_busy.wait],
  ])('a live action says why it waits (%j)', (input, reason) => {
    const plan = flowActions({ status: planBlocked('round2_fail'), presses: PAGE, ...input })
    expect(plan.more.find((a) => a.id === 'start_over')?.disabled).toBe(reason)
  })

  it.each(['start_over', 'check_again'] as const)('the pressed %s shows its busy label', (id) => {
    const plan = flowActions({ status: planBlocked('round2_fail'), presses: PAGE, pending: id })
    const a = plan.more.find((x) => x.id === id)!
    expect(a.disabled).toBe(a.label)
  })
})

describe('no name or sentence in the adapter', () => {
  it.each(['../flowRecord.ts', '../flowStepNames.ts'])('%s holds no sentence literal', (file) => {
    const src = readFileSync(new URL(file, import.meta.url), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/\/\/.*$/gm, '')
    const literals = src.match(/'[^'\n]*'|`[^`\n]*`/g) ?? []
    const sentences = literals.filter((l) => /[A-Za-z]{2,} [A-Za-z]{2,}/.test(l))
    expect(sentences).toEqual([])
  })
})

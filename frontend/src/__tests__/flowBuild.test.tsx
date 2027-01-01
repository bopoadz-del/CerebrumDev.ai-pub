/**
 * The flow build drawn with the build screen's own components: the step line
 * with the flow's nine names, the card face per state, Technical detail, and
 * the action bar (disabled with its reason until a route exists; Stop asks
 * first; Start over and Check again are live; no old typed chat action is
 * ever sent). Every name and sentence is read from flowStepNames.json.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Stepper } from '../stepper'
import { ActionBar } from '../actionBar'
import { FlowBuildPanel } from '../flowBuildPanel'
import { FLOW_NAMES, flowActions, flowToBuild } from '../flowRecord'
import { FLOW_REVIEW_STEP, FLOW_WIRE_IDS, FLOW_WORDS, fill } from '../flowStepNames'
import { STOP_CONFIRM, type ActionId } from '../buildActions'
import type { FlowStatus } from '../api/factory'
import { flowError, heldQa, notBuilt, notReady, planBlocked, running, storeGreen } from './flowFixtures'

const flowStatusMock = vi.fn()
const flowStartMock = vi.fn()
const chatStreamMock = vi.fn()
const coderControlMock = vi.fn()
const flowTryAgainMock = vi.fn()
const downloadMock = vi.fn()
const acceptMock = vi.fn()

vi.mock('../api/factory', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/factory')>()
  return {
    ...actual,
    chatStream: (...args: unknown[]) => chatStreamMock(...args),
    downloadProductPackage: (...args: unknown[]) => downloadMock(...args),
    product: {
      ...actual.product,
      flowStatus: (...args: unknown[]) => flowStatusMock(...args),
      flowStart: (...args: unknown[]) => flowStartMock(...args),
      coderControl: (...args: unknown[]) => coderControlMock(...args),
      flowTryAgain: (...args: unknown[]) => flowTryAgainMock(...args),
      flowAcceptUntried: (...args: unknown[]) => acceptMock(...args),
    },
  }
})

const W = FLOW_WORDS

beforeEach(() => {
  flowStatusMock.mockReset()
  flowStartMock.mockReset()
  chatStreamMock.mockReset()
  coderControlMock.mockReset()
  flowTryAgainMock.mockReset()
  downloadMock.mockReset()
  acceptMock.mockReset()
  flowStartMock.mockResolvedValue({ ok: true, status: 'queued', build_id: 'b2' })
})

async function mount(status: FlowStatus) {
  flowStatusMock.mockResolvedValue(status)
  render(<FlowBuildPanel sessionId="sess_flow" wide />)
  return await screen.findByTestId('floor-coder-takeover')
}

/** The card's text outside Technical detail: what the user reads on the face. */
function faceText(card: HTMLElement): string {
  const clone = card.cloneNode(true) as HTMLElement
  clone.querySelectorAll('[data-testid="floor-tech-detail"]').forEach((n) => n.remove())
  return clone.textContent ?? ''
}

describe('Stepper with the flow names', () => {
  it.each([running(2), running(7, { retry: true }), planBlocked('off_track'), flowError(3, 'CollectError')])(
    'nine dots labelled from the table, one step in focus',
    (status) => {
      render(<Stepper build={flowToBuild(status)} names={FLOW_NAMES} reviewStepId={FLOW_REVIEW_STEP} />)
      const names = screen.getAllByTestId('floor-stepper-name').map((n) => n.textContent)
      expect(names).toEqual(Object.values(W.steps).map((s) => s.label))
      const focus = screen
        .getAllByRole('listitem')
        .filter((li) => ['current', 'stopped', 'fixing'].includes(li.getAttribute('data-state') ?? ''))
      expect(focus).toHaveLength(1)
    },
  )

  it.each([
    [running(7, { retry: true }), 'floor-phase-grader-rework'],
    [heldQa(['x']), 'floor-phase-grader-failed'],
  ])('the review count sits on the Tester and Grader step', (status, testId) => {
    render(<Stepper build={flowToBuild(status)} names={FLOW_NAMES} reviewStepId={FLOW_REVIEW_STEP} />)
    const badge = screen.getByTestId(testId)
    expect(badge.closest('li')?.getAttribute('data-step')).toBe(FLOW_REVIEW_STEP)
  })
})

describe('FlowBuildPanel: the card face per state', () => {
  it.each([
    [running(2), W.faces.building, `Step 2 of 9 — ${W.steps['2'].running}`],
    [running(5), W.faces.building, `Step 5 of 9 — ${W.steps['5'].running}`],
  ])('running: the building sentence and the running line', async (status, sentence, line) => {
    const card = await mount(status)
    expect(within(card).getByTestId('floor-build-sentence')).toHaveTextContent(sentence)
    expect(within(card).getByTestId('floor-running-line')).toHaveTextContent(line)
    expect(within(card).getByTestId('floor-running-timers')).toHaveTextContent(/Started/)
  })

  it('a fix round: the flow fix-round line and the last-retry words', async () => {
    const card = await mount(running(7, { retry: true }))
    expect(within(card).getByTestId('floor-rework-line')).toHaveTextContent(W.faces.fix_round + W.faces.last_retry)
    expect(within(card).getByTestId('floor-grader-findings')).toHaveTextContent('orders cannot be cancelled')
  })

  it.each([
    [planBlocked('round2_fail'), W.stops.plan_blocked.check.round2_fail],
    [planBlocked('off_track', 'Start with the order page.'), 'Start with the order page.'],
    [heldQa(['totals are wrong']), W.stops.held_qa.check],
    [notReady(['environment']), W.gate_checks.environment],
    [flowError(7, 'StepOutOfTurn'), fill(W.stops.run_error.plain, { step: W.steps['7'].label })],
    [notBuilt(['exited 4'], 'Start again.', [[7, 'NOT_BUILT']]), W.stops.not_built.check],
    [notBuilt(['no file'], 'Restart with the same brief.', [[7, 'BUILT'], [8, 'RETRY'], [7, 'NOT_BUILT']]), 'Restart with the same brief.'],
  ])('stopped: the stop sentence from the table, no code on the face', async (status, words) => {
    const card = await mount(status)
    expect(within(card).getByTestId('floor-build-state')).toHaveTextContent(`Stopped at step ${status.stop!.step} of 9`)
    expect(within(card).getByTestId('floor-build-sentence')).toHaveTextContent(words)
    const face = faceText(card)
    for (const code of FLOW_WIRE_IDS) expect(face).not.toMatch(new RegExp(`\\b${code}\\b`))
    expect(face).not.toMatch(/None|undefined|null/)
  })

  it.each([
    [storeGreen(null), W.actions.download_platform.disabled_reason],
    [storeGreen('https://example.com/p.zip'), W.actions.download_platform.sub],
  ])('store green: Ready with the level and the product name', async (status, line) => {
    const card = await mount(status)
    expect(within(card).getByTestId('floor-build-state')).toHaveTextContent('Ready')
    expect(within(card).getByTestId('floor-ready-level')).toHaveTextContent('Prototype')
    expect(within(card).getByTestId('floor-product-title')).toHaveTextContent('Bakery Orders')
    expect(within(card).getByTestId('floor-build-sentence')).toHaveTextContent(W.faces.ready)
    expect(card).toHaveTextContent(line)
  })

  it.each([
    [{ text: 'pilot ready, except:', not_proven: ['PostgreSQL: it was not run on it', 'its Docker image'], inspected: 'inspected once' }],
    [{ text: 'pilot ready', not_proven: [], inspected: 'inspected twice' }],
  ])('store green at a level for real users: what it may be called, with all that was not proven', async (label) => {
    const card = await mount({ ...storeGreen(null), level: 'pilot', label })
    const said = within(card).getByTestId('flow-label')
    expect(said).toHaveTextContent(label.text)
    expect(said).toHaveTextContent(`(${label.inspected})`)
    expect(within(said).queryAllByRole('listitem')).toHaveLength(label.not_proven.length)
    for (const line of label.not_proven) expect(said).toHaveTextContent(line)
  })

  it.each([
    [planBlocked('off_track'), ['plan_blocked · off_track', 'the order page is missing']],
    [notReady(['qa_receipts', 'environment']), ['not_ready · qa_receipts · environment', 'qa_receipts: failed']],
    [heldQa(['no receipt printed']), ['held_qa', 'g0: no receipt printed']],
  ])('Technical detail holds the codes and the rows', async (status, texts) => {
    const card = await mount(status)
    const detail = within(card).getByTestId('floor-tech-detail')
    for (const t of texts) expect(detail).toHaveTextContent(t)
  })

  it.each([
    [['Your test_command ["pytest"] exited 4.', 'The end of its output: collected 0 items'], [[7, 'NOT_BUILT']]],
    [['These files are not on disk: app/main.py.'], [[7, 'BUILT'], [8, 'RETRY'], [7, 'NOT_BUILT']]],
  ] as [string[], [number, string][]][])('not_built: step 7 stopped, its round facts in Technical detail (%j)', async (reasons, ran) => {
    const card = await mount(notBuilt(reasons, 'Start again.', ran))
    expect(within(card).getByTestId('floor-build-state')).toHaveTextContent('Stopped at step 7 of 9')
    const detail = within(card).getByTestId('floor-tech-detail')
    expect(detail).toHaveTextContent(W.detail.build_reasons)
    const items = within(detail).getByTestId('flow-build-reasons').querySelectorAll('li')
    expect(Array.from(items).map((li) => li.textContent)).toEqual(reasons)
    for (const r of reasons) expect(faceText(card)).not.toContain(r)
  })
})

describe('What was written and nobody saw', () => {
  it.each([
    [{ saved: true, url: 'https://github.com/o/r/tree/build/p' }, `${W.detail.saved}: https://github.com/o/r/tree/build/p`],
    [{ saved: false, why: 'BuildsPushError' }, `${W.detail.not_saved}: BuildsPushError`],
  ])('where the product was saved, or why not (%j)', async (saved, line) => {
    const card = await mount({ ...storeGreen(null), saved })
    expect(within(card).getByTestId('flow-saved')).toHaveTextContent(line)
  })

  it.each([
    [['an address any user can point anywhere'], ['keep the adapters thin']],
    [['first warning', 'second warning'], []],
    [[], ['only advice']],
  ])('the Grader\'s notes %j and the Architect\'s advice %j are in Technical detail, never on the face', async (notes, advice) => {
    const base = storeGreen(null)
    const card = await mount({
      ...base,
      qa_findings: { tester: { status: 'PASS', reason: '' }, grader: { status: 'PASS', reason: '' }, rows: [], notes },
      plan_review: { decision: 'approved', rounds: 2, budget: 2, feedback_rounds: 1, findings: [], advice },
    })
    const detail = within(card).getByTestId('floor-tech-detail')
    const items = (id: string) => Array.from(within(detail).queryByTestId(id)?.querySelectorAll('li') ?? []).map((li) => li.textContent)
    expect(items('flow-grader-notes')).toEqual(notes)
    expect(items('flow-plan-advice')).toEqual(advice)
    if (notes.length) expect(detail).toHaveTextContent(W.detail.grader_notes)
    for (const text of [...notes, ...advice]) expect(faceText(card)).not.toContain(text)
  })
})

describe('FlowBuildPanel: what was tried', () => {
  const count = (held: number, failed = 0, not_run = 0) => ({ held, failed, not_run })
  it.each([
    [
      { seconds: 179.2, limit_s: 300, routes: count(54), stories: count(6, 5, 1), sent_at_once: count(3), safety_named: true, untried: [
        { id: 'a7', line: 'a pour. When its place is corrected: the approval falls', why: 'no story tries it', safety: true },
        { id: 'r2 POST /pours', line: 'a pour. Two on one day', why: 'the story could not be run', safety: false }] },
      ['Functions: 54 held, 0 failed, 0 could not be tried', 'Whole pieces of work: 6 held, 5 failed, 1 could not be tried', 'Sent several times at once: 3 held, 0 failed, 0 could not be tried', 'The tests took 179.2 of the 300 seconds they have'],
      ['Safety rule: a pour. When its place is corrected: the approval falls (no story tries it)', 'a pour. Two on one day (the story could not be run)'],
    ],
    [
      { seconds: null, limit_s: null, routes: count(8, 1), stories: count(2), sent_at_once: count(0, 0, 2), safety_named: false, untried: [
        { id: 'a1', line: 'a quote. Can there be two: no', why: 'one desk does it', safety: false }] },
      ['Functions: 8 held, 1 failed, 0 could not be tried', 'Whole pieces of work: 2 held, 0 failed, 0 could not be tried', 'Sent several times at once: 0 held, 0 failed, 2 could not be tried'],
      ['a quote. Can there be two: no (one desk does it)'],
    ],
    [
      { seconds: 2, limit_s: 300, routes: count(1), stories: count(1), sent_at_once: count(1), safety_named: false, untried: [] },
      ['Functions: 1 held, 0 failed, 0 could not be tried', 'Whole pieces of work: 1 held, 0 failed, 0 could not be tried', 'Sent several times at once: 1 held, 0 failed, 0 could not be tried', 'The tests took 2 of the 300 seconds they have'],
      [],
    ],
  ])('the counts, the time and what nobody tried', async (quality, tried, untried) => {
    const card = await mount({ ...storeGreen(null), quality })
    const detail = within(card).getByTestId('floor-tech-detail')
    const items = (id: string) => Array.from(within(detail).queryByTestId(id)?.querySelectorAll('li') ?? []).map((li) => li.textContent)
    expect(items('flow-tried')).toEqual(tried)
    expect(items('flow-untried')).toEqual(untried)
    const unnamed = within(detail).queryByText(W.detail.quality_safety_unnamed)
    expect(Boolean(unnamed)).toBe(!quality.safety_named && untried.length > 0)
  })
})

describe('FlowBuildPanel: a safety rule nobody tried', () => {
  const text = 'not pilot ready: nobody tried these rules, which guard people, money or data:'
  const pour = { id: 'a7', line: 'a pour. When its place is corrected: the approval falls', why: 'no story tries it' }
  const dose = { id: 'r1 POST /doses', line: 'a dose. Only a nurse gives it', why: '' }
  it.each([
    [pour, dose, ['PostgreSQL: it was not run on it']],
    [dose, pour, []],
  ])('is named with a button of its own, and the press accepts that one only', async (first, second, not_proven) => {
    const label = { text, not_proven, inspected: 'inspected once', blocked: [first, second] }
    const card = await mount({ ...storeGreen(null), level: 'pilot', label })
    const rows = within(within(card).getByTestId('flow-blocked')).getAllByRole('listitem')
    expect(rows.map((row) => row.textContent?.includes(first.line))).toEqual([true, false])
    if (first.why) expect(rows[0]).toHaveTextContent(`(${first.why})`)
    expect(Boolean(within(card).queryByText(W.detail.also_not_proven))).toBe(not_proven.length > 0)
    acceptMock.mockResolvedValue({ ok: true, left: 1 })
    flowStatusMock.mockResolvedValue({ ...storeGreen(null), level: 'pilot', label: { ...label, blocked: [second] } })
    fireEvent.click(within(rows[0]).getByRole('button', { name: W.detail.accept_untried }))
    await waitFor(() => expect(within(card).getByTestId('flow-label')).not.toHaveTextContent(first.line))
    expect(acceptMock.mock.calls).toEqual([['sess_flow', first.id]])
    expect(within(card).getByTestId('flow-blocked')).toHaveTextContent(second.line)
  })

  it.each([
    [[pour], null],
    [[dose, pour], null],
    [[], 'Pilot'],
  ])('the level stands beside Ready only when no rule still blocks it', async (blocked, level) => {
    const card = await mount({ ...storeGreen(null), level: 'pilot', label: { text, not_proven: [], inspected: 'not inspected', blocked } })
    expect(within(card).getByTestId('floor-build-state')).toHaveTextContent('Ready')
    expect(within(card).queryByTestId('floor-ready-level')?.textContent?.includes(String(level)) ?? null).toBe(level ? true : null)
  })

  it.each([pour, dose])('a press that is refused says so and the rule stays', async (rule) => {
    const card = await mount({ ...storeGreen(null), level: 'pilot', label: { text, not_proven: [], inspected: 'inspected once', blocked: [rule] } })
    acceptMock.mockRejectedValue(new Error('x'))
    fireEvent.click(within(card).getByRole('button', { name: W.detail.accept_untried }))
    expect(await within(card).findByRole('alert')).toBeInTheDocument()
    expect(within(card).getByTestId('flow-blocked')).toHaveTextContent(rule.line)
    expect(within(card).getByRole('button', { name: W.detail.accept_untried })).toBeEnabled()
  })
})

describe('FlowBuildPanel: the action bar', () => {
  it.each([
    [null, W.action_results.download_platform],
    [new Error('x'), W.action_results.download_failed],
  ])('store green: the press asks the server for the zip and says how it went (%s)', async (refused, line) => {
    if (refused) downloadMock.mockRejectedValue(refused)
    else downloadMock.mockResolvedValue(undefined)
    const card = await mount({ ...storeGreen(null), actions: ['check_again', 'download_platform', 'start_over'] })
    fireEvent.click(within(card).getByText(W.actions.download_platform.label))
    expect(await screen.findByText(line)).toBeInTheDocument()
    expect(downloadMock.mock.calls).toEqual([['sess_flow']])
  })

  it('a held build whose copy the server offers downloads as not passed', async () => {
    downloadMock.mockResolvedValue(undefined)
    const card = await mount({ ...heldQa(['x']), actions: ['check_again', 'try_again', 'download_copy', 'start_over'] })
    fireEvent.click(within(card).getByTestId('floor-take-copy'))
    expect(await screen.findByText(W.action_results.download_platform)).toBeInTheDocument()
    expect(downloadMock.mock.calls).toEqual([['sess_flow', { asIs: true }]])
  })

  it.each([
    [running(4), 'floor-coder-stop', W.actions.stop.disabled_reason],
    [planBlocked('round2_fail'), 'floor-try-again', W.actions.try_again.disabled_reason],
    [heldQa(['x']), 'floor-take-copy', W.actions.download_copy.disabled_reason],
  ])('an action whose route does not exist is disabled with its reason', async (status, testId, reason) => {
    const card = await mount(status)
    const button = within(card).getByTestId(testId)
    expect(button).toBeDisabled()
    expect(card).toHaveTextContent(reason)
  })

  it.each([
    [['check_again', 'stop'], new Set<ActionId>(['stop'])],
    [['stop'], new Set<ActionId>(['stop', 'check_again'])],
  ] as const)('Stop asks first once its route is listed', (actions, presses) => {
    const onRun = vi.fn()
    const plan = flowActions({ status: { ...running(7), actions: [...actions] }, presses })
    render(<ActionBar plan={plan} placement="card" onRun={onRun} />)
    fireEvent.click(screen.getByTestId('floor-coder-stop'))
    expect(screen.getByText(STOP_CONFIRM.question)).toBeInTheDocument()
    expect(onRun).not.toHaveBeenCalled()
  })

  it.each([running(4), running(7)])('Stop, once the server lists it, asks first and posts the owner stop', async (base) => {
    const card = await mount({ ...base, actions: ['check_again', 'stop'] })
    coderControlMock.mockResolvedValue({ ok: true, control: { action: 'stop' } })
    const calls = flowStatusMock.mock.calls.length
    fireEvent.click(within(card).getByTestId('floor-coder-stop'))
    expect(screen.getByText(STOP_CONFIRM.question)).toBeInTheDocument()
    expect(coderControlMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('floor-confirm-go'))
    await waitFor(() => expect(coderControlMock).toHaveBeenCalledWith('sess_flow', 'stop'))
    expect(await screen.findByText(W.action_results.stop)).toBeInTheDocument()
    await waitFor(() => expect(flowStatusMock.mock.calls.length).toBeGreaterThan(calls))
    expect(chatStreamMock).not.toHaveBeenCalled()
  })

  it.each([flowError(3, 'CollectError'), flowError(7, 'StepOutOfTurn')])(
    'Try again, once the server lists it, posts flow/try-again and reads the status again',
    async (base) => {
      const card = await mount({ ...base, actions: ['check_again', 'try_again', 'start_over'] })
      flowTryAgainMock.mockResolvedValue({ ok: true, status: 'queued', build_id: 'b1', step: 3, status_url: '' })
      const calls = flowStatusMock.mock.calls.length
      fireEvent.click(within(card).getByTestId('floor-try-again'))
      await waitFor(() => expect(flowTryAgainMock).toHaveBeenCalledWith('sess_flow'))
      expect(await screen.findByText(W.action_results.try_again)).toBeInTheDocument()
      await waitFor(() => expect(flowStatusMock.mock.calls.length).toBeGreaterThan(calls))
      expect(flowStartMock).not.toHaveBeenCalled()
      expect(chatStreamMock).not.toHaveBeenCalled()
    },
  )

  it.each([
    [running(5), 'stop'],
    [flowError(3, 'CollectError'), 'try_again'],
  ] as const)('a refused press shows the failure and sends nothing else', async (base, id) => {
    const card = await mount({ ...base, actions: ['check_again', id] })
    coderControlMock.mockRejectedValue(new Error('409'))
    flowTryAgainMock.mockRejectedValue(new Error('409'))
    fireEvent.click(within(card).getByTestId(id === 'stop' ? 'floor-coder-stop' : 'floor-try-again'))
    if (id === 'stop') fireEvent.click(screen.getByTestId('floor-confirm-go'))
    await waitFor(() => expect(id === 'stop' ? coderControlMock : flowTryAgainMock).toHaveBeenCalled())
    expect(screen.queryByText(W.action_results[id])).not.toBeInTheDocument()
    expect(flowStartMock).not.toHaveBeenCalled()
  })

  it.each([planBlocked('off_track'), flowError(3, 'CollectError')])('Check again reads the status once more', async (status) => {
    const card = await mount(status)
    const calls = flowStatusMock.mock.calls.length
    fireEvent.click(within(card).getByRole('button', { name: /More/ }))
    fireEvent.click(screen.getByTestId('floor-check-again'))
    await waitFor(() => expect(flowStatusMock.mock.calls.length).toBeGreaterThan(calls))
    expect(await screen.findByText(W.action_results.check_again)).toBeInTheDocument()
  })

  it.each([heldQa(['x']), notReady(['environment'])])('Start over posts the stored chat brief to flow/start', async (status) => {
    const card = await mount(status)
    fireEvent.click(within(card).getByRole('button', { name: /More/ }))
    fireEvent.click(screen.getByTestId('floor-start-over'))
    fireEvent.click(screen.getByRole('button', { name: 'Start from scratch' }))
    await waitFor(() => expect(flowStartMock).toHaveBeenCalledWith('sess_flow', status.chat_brief))
    expect(await screen.findByText(W.action_results.start_over)).toBeInTheDocument()
  })

  it.each([planBlocked('round2_fail'), storeGreen(null)])('no flow press sends an old typed chat action', async (status) => {
    const card = await mount(status)
    for (const button of within(card).getAllByRole('button')) fireEvent.click(button)
    await waitFor(() => expect(flowStatusMock).toHaveBeenCalled())
    expect(chatStreamMock).not.toHaveBeenCalled()
    expect(coderControlMock).not.toHaveBeenCalled()
  })
})

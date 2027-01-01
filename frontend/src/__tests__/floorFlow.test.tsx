/**
 * The Floor with a flow build: the build card mounts from GET /product and
 * polls flow-status; it appears after Approve without a reload; the brief
 * survives a reload; the composer is locked while the run runs; polling ends
 * when the server sends a stop and goes on through not_started only after
 * this page's own start; a runner session is drawn exactly as before.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Floor } from '../App'
import { Platforms } from '../accountViews'
import { stopWords } from '../stopSentence'
import { FLOW_NAMES } from '../flowRecord'
import { FlowBuildPanel, RETRY_MS } from '../flowBuildPanel'
import { FlowPlatformCard } from '../flowPlatform'
import { FLOW_WORDS } from '../flowStepNames'
import type { FlowStatus } from '../api/factory'
import { NOT_STARTED, flowError, notBuilt, planBlocked, running, storeGreen } from './flowFixtures'

const chatStreamMock = vi.fn()
const watchBuildMock = vi.fn()
const getMock = vi.fn()
const flowStatusMock = vi.fn()
const sessionStateMock = vi.fn()
const getHealthMock = vi.fn()
const downloadMock = vi.fn()

vi.mock('../api/factory', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/factory')>()
  return {
    ...actual,
    chatStream: (...args: unknown[]) => chatStreamMock(...args),
    watchBuildStatus: (...args: unknown[]) => watchBuildMock(...args),
    getHealth: (...args: unknown[]) => getHealthMock(...args),
    downloadProductPackage: (...args: unknown[]) => downloadMock(...args),
    product: {
      ...actual.product,
      get: (...args: unknown[]) => getMock(...args),
      flowStatus: (...args: unknown[]) => flowStatusMock(...args),
      verticals: () => Promise.resolve({ verticals: [], chosen: null, default: 'general' }),
    },
    sessions: { ...actual.sessions, state: (...args: unknown[]) => sessionStateMock(...args) },
  }
})

const BRIEF = { level: 'prototype', features: [{ text: 'take bakery orders' }, { text: 'print a receipt' }] }

function flowDesign(withRun: boolean) {
  return {
    build_engine: 'flow',
    generation: withRun ? { engine: 'flow', output_dir: '/x', build_id: 'b1', level: 'prototype', chat_brief: BRIEF } : null,
  }
}

beforeEach(() => {
  chatStreamMock.mockReset()
  watchBuildMock.mockReset()
  getMock.mockReset()
  flowStatusMock.mockReset()
  sessionStateMock.mockReset()
  sessionStateMock.mockResolvedValue({ chat_history: [] })
  getHealthMock.mockReset()
  getHealthMock.mockResolvedValue({ factory_code_cli: { available: true, credentials_file_present: true } })
  watchBuildMock.mockResolvedValue(undefined)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('Floor with a flow build', () => {
  it.each([
    [running(3), 'Building'],
    [planBlocked('off_track'), 'Stopped'],
  ])('mounts the build card from GET /product and reads flow-status', async (status, word) => {
    getMock.mockResolvedValue(flowDesign(true))
    flowStatusMock.mockResolvedValue(status)
    render(<Floor sessionId="sess_f" goPlatforms={() => {}} />)
    expect(await screen.findByTestId('flow-build-panel')).toBeInTheDocument()
    expect(screen.getByTestId('floor-build-state')).toHaveTextContent(word)
    expect(flowStatusMock).toHaveBeenCalledWith('sess_f')
    expect(watchBuildMock).not.toHaveBeenCalled()
  })

  it.each([[BRIEF.features.map((f) => f.text)], [['take bakery orders']]])(
    'the brief hydrates from generation.chat_brief after a reload (%j)',
    async (features: string[]) => {
      getMock.mockResolvedValue({
        ...flowDesign(true),
        generation: { ...flowDesign(true).generation, chat_brief: { level: 'prototype', features: features.map((text) => ({ text })) } },
      })
      flowStatusMock.mockResolvedValue(running(2))
      render(<Floor sessionId="sess_f" goPlatforms={() => {}} />)
      const card = await screen.findByTestId('flow-brief-features')
      expect(Array.from(card.querySelectorAll('li')).map((li) => li.textContent)).toEqual(features)
      expect(screen.getByTestId('brief-card')).toHaveTextContent(FLOW_WORDS.blueprint.brief_title)
      expect(screen.getByTestId('brief-feature-count')).toHaveTextContent(`${features.length} feature`)
      expect(screen.queryByTestId('brief-missing')).toBeNull()
    },
  )

  it.each([[['job_posting']], [['job_posting', 'bidding', 'invoices']]])(
    'the brief counts what the Architect drafted once there is an order (%j)',
    async (ids: string[]) => {
      getMock.mockResolvedValue(flowDesign(true))
      flowStatusMock.mockResolvedValue({
        ...running(7),
        order: { level: 'pilot', product_name: 'p', capabilities: ids.map((id) => ({ id, description: id, origin: 'user' })) },
      })
      render(<Floor sessionId="sess_f" goPlatforms={() => {}} />)
      await waitFor(() => expect(screen.getByTestId('brief-feature-count')).toHaveTextContent(new RegExp(`^${ids.length} feature`)))
    },
  )

  it.each([
    [running(7), true],
    [storeGreen(null), false],
  ])('the composer is locked only while the run runs', async (status, locked) => {
    getMock.mockResolvedValue(flowDesign(true))
    flowStatusMock.mockResolvedValue(status)
    render(<Floor sessionId="sess_f" goPlatforms={() => {}} />)
    await screen.findByTestId('flow-build-panel')
    const input = screen.getByRole('textbox')
    await waitFor(() => (locked ? expect(input).toBeDisabled() : expect(input).toBeEnabled()))
  })

  it.each([running(2), running(4)])('the card appears after Approve without a reload', async (status) => {
    getMock.mockResolvedValueOnce(flowDesign(false)).mockResolvedValue(flowDesign(true))
    flowStatusMock.mockResolvedValue(status)
    chatStreamMock.mockImplementation(async (_sid: string, _msg: string, onEvent: (ev: { event: string; data: unknown }) => void, ...rest: unknown[]) => {
      const typed = rest[2] as { action?: string } | undefined
      if (typed?.action === 'approve') {
        onEvent({ event: 'info', data: { ok: true, summary: 'Build started.', stream_delta: false, controls: [] } })
        return
      }
      onEvent({ event: 'chat_brief', data: BRIEF })
      onEvent({ event: 'info', data: { ok: true, controls: ['approve'] } })
    })
    render(<Floor sessionId="sess_f" goPlatforms={() => {}} />)
    await waitFor(() => expect(getMock).toHaveBeenCalledTimes(1))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'a bakery order platform' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    const approve = await screen.findByTestId('floor-flow-approve')
    expect(approve).toHaveTextContent(FLOW_WORDS.blueprint.approve)
    expect(screen.queryByTestId('flow-build-panel')).toBeNull()
    fireEvent.click(approve)
    expect(await screen.findByTestId('flow-build-panel')).toBeInTheDocument()
    expect(getMock).toHaveBeenCalledTimes(2)
    expect(chatStreamMock.mock.calls.map((c) => (c[5] as { action?: string } | undefined)?.action)).toEqual([undefined, 'approve'])
  })

  it.each([1, 2])('after Approve a failed read of the design is made again until the card appears (%s failed)', async (failed) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    getMock.mockResolvedValueOnce(flowDesign(false))
    for (let i = 0; i < failed; i += 1) getMock.mockRejectedValueOnce(new Error('the server is restarting'))
    getMock.mockResolvedValue(flowDesign(true))
    flowStatusMock.mockResolvedValue(running(2))
    chatStreamMock.mockImplementation(async (_sid: string, _msg: string, onEvent: (ev: { event: string; data: unknown }) => void, ...rest: unknown[]) => {
      const typed = rest[2] as { action?: string } | undefined
      if (typed?.action === 'approve') {
        onEvent({ event: 'info', data: { ok: true, summary: 'Build started.', stream_delta: false, controls: [] } })
        return
      }
      onEvent({ event: 'chat_brief', data: BRIEF })
      onEvent({ event: 'info', data: { ok: true, controls: ['approve'] } })
    })
    render(<Floor sessionId="sess_f" goPlatforms={() => {}} />)
    await waitFor(() => expect(getMock).toHaveBeenCalledTimes(1))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'a bakery order platform' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    fireEvent.click(await screen.findByTestId('floor-flow-approve'))
    await waitFor(() => expect(getMock).toHaveBeenCalledTimes(2))
    for (let i = 1; i <= failed; i += 1) {
      expect(screen.queryByTestId('flow-build-panel')).toBeNull()
      await act(async () => {
        await vi.advanceTimersByTimeAsync(RETRY_MS)
      })
      expect(getMock).toHaveBeenCalledTimes(2 + i)
    }
    expect(await screen.findByTestId('flow-build-panel')).toBeInTheDocument()
    expect(getMock).toHaveBeenCalledTimes(2 + failed)
  })

  it.each(['runner', 'none'])('a %s session draws no flow card and reads no flow status', async (engine) => {
    getMock.mockResolvedValue(engine === 'runner' ? { generation: { engine: 'runner', output_dir: '/r' } } : {})
    render(<Floor sessionId="sess_r" goPlatforms={() => {}} />)
    await waitFor(() => expect(getMock).toHaveBeenCalled())
    if (engine === 'runner') await screen.findByTestId('floor-coder-takeover')
    expect(screen.queryByTestId('flow-build-panel')).toBeNull()
    expect(flowStatusMock).not.toHaveBeenCalled()
    expect((watchBuildMock.mock.calls.length > 0) === (engine === 'runner')).toBe(true)
  })
})

describe('FlowBuildPanel polling', () => {
  async function ticks(n: number) {
    for (let i = 0; i < n; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
    }
  }

  it.each([
    [[running(5), planBlocked('round2_fail'), running(5)], 2],
    [[running(5), running(6), flowError(6, 'GraderRefused'), running(6)], 3],
    [[running(7), notBuilt(['exited 4'], 'Start again.', [[7, 'NOT_BUILT']]), running(7)], 2],
    [[notBuilt(['no file'], 'Restart.', [[7, 'BUILT'], [8, 'RETRY'], [7, 'NOT_BUILT']]), running(7)], 1],
  ])('ends when the server sends a stop', async (sequence: FlowStatus[], calls: number) => {
    vi.useFakeTimers()
    sequence.forEach((s) => flowStatusMock.mockResolvedValueOnce(s))
    render(<FlowBuildPanel sessionId="sess_p" />)
    await ticks(sequence.length + 2)
    expect(flowStatusMock).toHaveBeenCalledTimes(calls)
  })

  it.each([
    [true, 2],
    [false, 1],
  ])('goes on through not_started only after this page started the build (startedHere=%s)', async (startedHere, calls) => {
    vi.useFakeTimers()
    flowStatusMock.mockResolvedValueOnce(NOT_STARTED).mockResolvedValueOnce(planBlocked('off_track'))
    render(<FlowBuildPanel sessionId="sess_p" startedHere={startedHere} />)
    await ticks(3)
    expect(flowStatusMock).toHaveBeenCalledTimes(calls)
  })
})

describe('a failed status read (the server restarting) is made again', () => {
  async function pass(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  }

  it.each([
    ['the build card', RETRY_MS, 1],
    ['the build card', RETRY_MS, 2],
    ['the Your Platforms card', 4000, 1],
    ['the Your Platforms card', 4000, 2],
  ])('%s reads again %s ms after each of %s failed reads, and ends on the stop', async (card, wait, failed) => {
    vi.useFakeTimers()
    for (let i = 0; i < failed; i += 1) flowStatusMock.mockRejectedValueOnce(new Error('the server is restarting'))
    flowStatusMock.mockResolvedValueOnce(running(5)).mockResolvedValueOnce(planBlocked('round2_fail')).mockResolvedValue(running(5))
    if (card === 'the build card') render(<FlowBuildPanel sessionId="sess_p" />)
    else render(<FlowPlatformCard sessionId="sess_p" fallbackTitle="t" />)
    await pass(0)
    for (let i = 1; i <= failed; i += 1) {
      expect(flowStatusMock).toHaveBeenCalledTimes(i)
      await pass(wait - 1)
      expect(flowStatusMock).toHaveBeenCalledTimes(i)
      await pass(1)
      expect(flowStatusMock).toHaveBeenCalledTimes(i + 1)
    }
    await pass(20000)
    expect(flowStatusMock).toHaveBeenCalledTimes(failed + 2)
  })
})

describe('Your Platforms with a flow build', () => {
  it.each([
    [null, FLOW_WORDS.action_results.download_platform],
    [new Error('x'), FLOW_WORDS.action_results.download_failed],
  ])('a store-green build downloads from its card and says how it went (%s)', async (refused, line) => {
    downloadMock.mockReset()
    if (refused) downloadMock.mockRejectedValue(refused)
    else downloadMock.mockResolvedValue(undefined)
    const green = { ...storeGreen(null), actions: ['check_again', 'download_platform', 'start_over'] }
    flowStatusMock.mockResolvedValue(green)
    render(<FlowPlatformCard sessionId="sess_dl" seed={green} fallbackTitle="x" />)
    fireEvent.click(await screen.findByTestId('platforms-flow-download'))
    expect(await screen.findByTestId('platforms-flow-download-said')).toHaveTextContent(line)
    expect(downloadMock.mock.calls).toEqual([['sess_dl']])
    expect(screen.queryByTestId('platforms-flow-download-reason')).toBeNull()
  })

  it.each([
    [storeGreen(null), FLOW_WORDS.platforms.ready, FLOW_WORDS.actions.download_platform.disabled_reason],
    [planBlocked('round2_fail'), FLOW_WORDS.platforms.stopped, null],
  ])('reads the flow status through the same record', async (status, word, reason) => {
    getMock.mockResolvedValue({ ...flowDesign(true), generation: { ...flowDesign(true).generation, build: status } })
    flowStatusMock.mockResolvedValue(status)
    render(<Platforms sessionId="sess_pf" />)
    expect(await screen.findByTestId('platforms-flow-state')).toHaveTextContent(word)
    expect(screen.getByTestId('platforms-product-title')).toHaveTextContent('Bakery Orders')
    expect(screen.getByTestId('platforms-flow-level')).toHaveTextContent('Prototype')
    if (reason) expect(screen.getByTestId('platforms-flow-download-reason')).toHaveTextContent(reason)
    else expect(screen.queryByTestId('platforms-flow-download')).toBeNull()
    expect(watchBuildMock).not.toHaveBeenCalled()
  })

  it.each([
    [[{ id: 'a1', line: 'one rule', why: 'no story tries it' }], null],
    [[{ id: 'a1', line: 'one rule', why: '' }, { id: 'r2 POST /x', line: 'another rule', why: '' }], null],
    [[], 'Pilot'],
  ])('its card names the level beside Ready only when no rule still blocks it (%j)', async (blocked, level) => {
    const status = {
      ...storeGreen(null),
      level: 'pilot',
      label: { text: 'not pilot ready', not_proven: [], inspected: 'not inspected', blocked },
    }
    flowStatusMock.mockResolvedValue(status)
    render(<FlowPlatformCard sessionId="sess_lv" seed={status} fallbackTitle="x" />)
    expect(await screen.findByTestId('platforms-flow-state')).toHaveTextContent(FLOW_WORDS.platforms.ready)
    expect(screen.queryByTestId('platforms-flow-level')?.textContent ?? null).toBe(level)
  })

  it.each(['runner', 'none'])('a %s session keeps the runner panel and reads no flow status', async (engine) => {
    getMock.mockResolvedValue(engine === 'runner' ? { generation: { engine: 'runner', output_dir: '/r' } } : {})
    render(<Platforms sessionId="sess_pr" />)
    await waitFor(() => expect(getMock).toHaveBeenCalled())
    expect(screen.queryByTestId('platforms-flow-panel')).toBeNull()
    expect(flowStatusMock).not.toHaveBeenCalled()
  })
})

describe('stopWords with the flow names', () => {
  it.each([
    ['7', FLOW_WORDS.steps['7'].running],
    ['3', FLOW_WORDS.steps['3'].running],
  ])('a time-out at flow step %s names the step from the flow table', (step, running) => {
    const words = stopWords({ kind: 'time_ran_out', step, step_index: Number(step), steps_total: 9 }, { names: FLOW_NAMES })
    expect(words.sentence.startsWith(`${running} ran out of time`)).toBe(true)
    expect(words.where).toBe(`step ${step} of 9`)
  })
})

/**
 * PR-04: the "Your brief" card, pinned at the top of the Floor in every state.
 * All values below are invented test data; the card reads only what it is given.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { BriefCard, briefStatus, levelIntake, readableName, type BriefStatus } from '../briefCard'
import { BUILD_LEVELS, type IntakeState } from '../api/factory'

const getMock = vi.fn()
const intakeMock = vi.fn()
const sessionStateMock = vi.fn()
const watchBuildMock = vi.fn()
const getHealthMock = vi.fn()

vi.mock('../api/factory', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/factory')>()
  return {
    ...actual,
    watchBuildStatus: (...args: unknown[]) => watchBuildMock(...args),
    getHealth: (...args: unknown[]) => getHealthMock(...args),
    product: {
      ...actual.product,
      get: (...args: unknown[]) => getMock(...args),
      intake: (...args: unknown[]) => intakeMock(...args),
    },
    sessions: {
      ...actual.sessions,
      state: (...args: unknown[]) => sessionStateMock(...args),
    },
  }
})

// The levels come from the shared action spec; the card names none itself.
const [LEVEL, OTHER] = BUILD_LEVELS
const DECLARED = { build_level: LEVEL }

function brief(intake: IntakeState, status: BriefStatus, features: string[] | null = null, approved = false) {
  return render(
    <BriefCard
      intake={intake}
      status={status}
      features={features}
      featuresApproved={approved}
      productName="Dock Ledger"
      delivery="zip"
      firstAsk="A ledger for dock bookings."
      onTyped={vi.fn()}
      onEdit={vi.fn()}
    />,
  )
}

describe('briefStatus: one word for the state of the brief', () => {
  const declared: IntakeState = { declared: DECLARED, proposal: null }
  it.each([
    [{ intake: { declared: {}, proposal: null }, approved: false }, 'draft'],
    [{ intake: { declared: {}, proposal: { build_level: OTHER } }, approved: false }, 'suggested by chat'],
    [{ intake: declared, approved: true, buildState: 'building' }, 'locked'],
    [{ intake: declared, approved: true, buildState: 'failed' }, 'stopped'],
    [{ intake: declared, approved: true, buildState: 'stalled' }, 'stopped'],
    [{ intake: declared, approved: true, buildState: 'succeeded' }, 'built'],
    [{ intake: { ...declared, reopened: true }, approved: true, buildState: 'failed' }, 'draft'],
    // PR-09: a reopened brief is pre-filled with the declared answers; a
    // proposal that changes nothing is not a suggestion.
    [{ intake: { declared: DECLARED, proposal: { ...DECLARED }, reopened: true }, approved: true, buildState: 'failed' }, 'draft'],
    [{ intake: { declared: DECLARED, proposal: { build_level: OTHER }, reopened: true }, approved: true, buildState: 'failed' }, 'suggested by chat'],
  ] as const)('%o -> %s', (input, want) => {
    expect(briefStatus(input as Parameters<typeof briefStatus>[0])).toBe(want)
  })
})

describe('the brief card', () => {
  it.each(['draft', 'suggested by chat', 'locked', 'stopped', 'built'] as BriefStatus[])(
    'renders in the %s state with its status word and values, never greyed',
    (status) => {
      brief({ declared: DECLARED, proposal: null }, status, ['dock_bookings'], status !== 'draft')
      const card = screen.getByTestId('brief-card')
      expect(screen.getByTestId('brief-status')).toHaveTextContent(status)
      expect(screen.getByTestId('brief-values')).toHaveTextContent(readableName(LEVEL))
      expect(card.className).not.toMatch(/\bdim\b/)
      const editable = status === 'draft' || status === 'suggested by chat'
      expect(screen.queryByTestId('intake-change') !== null).toBe(editable)
    },
  )

  it.each([0, 1])('the brief holds the build level and no other answer (level %i)', (i) => {
    const level = BUILD_LEVELS[i]
    brief({ declared: { build_level: level }, proposal: null }, 'locked', ['dock_bookings'], true)
    fireEvent.click(screen.getByTestId('brief-expand'))
    expect(screen.getByTestId('brief-build_level')).toHaveTextContent(readableName(level))
    for (const gone of ['vertical', 'country', 'currency']) {
      expect(screen.queryByTestId(`brief-${gone}`)).toBeNull()
    }
    expect(screen.getByTestId('brief-details')).not.toHaveTextContent(/industry|country|currency/i)
  })

  it('a missing build level reads "Not set"', () => {
    brief({ declared: { build_level: null }, proposal: null }, 'draft')
    expect(screen.getByTestId('brief-missing')).toHaveTextContent('Not set: build level')
    fireEvent.click(screen.getByTestId('brief-expand'))
    expect(screen.getByTestId('brief-build_level')).toHaveTextContent('Not set')
  })

  it('a suggested level is its own strip and does not replace the saved level', () => {
    brief({ declared: DECLARED, proposal: { build_level: OTHER } }, 'suggested by chat')
    expect(screen.getByTestId('intake-proposal')).toHaveTextContent(readableName(OTHER))
    expect(screen.getByTestId('brief-values')).toHaveTextContent(readableName(LEVEL))
    expect(screen.getByTestId('brief-values')).not.toHaveTextContent(readableName(OTHER))
    expect(screen.getByRole('button', { name: 'Confirm these' })).toBeEnabled()
  })

  it('lists the features by name with the count, and what the user asked for', () => {
    brief({ declared: DECLARED, proposal: null }, 'locked', ['dock_bookings', 'berth_plan'], true)
    expect(screen.getByTestId('brief-feature-count')).toHaveTextContent('2 features')
    fireEvent.click(screen.getByTestId('brief-expand'))
    const list = screen.getByTestId('brief-features')
    expect(within(list).getByText('Dock bookings')).toBeInTheDocument()
    expect(within(list).getByText('Berth plan')).toBeInTheDocument()
    expect(screen.getByTestId('brief-details')).toHaveTextContent('A ledger for dock bookings.')
  })
})

describe('the Floor restores the approved features from GET /product', () => {
  beforeEach(() => {
    getMock.mockReset()
    intakeMock.mockReset()
    sessionStateMock.mockReset()
    watchBuildMock.mockReset()
    getHealthMock.mockReset()
    getHealthMock.mockResolvedValue({ factory_code_cli: { available: true, credentials_file_present: true } })
    sessionStateMock.mockResolvedValue({ chat_history: [{ role: 'user', content: 'A ledger for dock bookings.' }] })
    intakeMock.mockResolvedValue({ intake: { declared: DECLARED, proposal: null } })
    watchBuildMock.mockImplementation(async (_sid: string, onProgress: (s: object) => void) => {
      onProgress({ state: 'building', phases_done: 2, phases_total: 5 })
    })
    getMock.mockResolvedValue({
      blueprint: {
        product_name: 'Dock Ledger',
        capabilities: [{ id: 'dock_bookings' }, { id: 'berth_plan' }, { id: 'audit' }],
      },
      blueprint_approved: true,
      generation: { engine: 'runner', product_id: 'dock-ledger', triggered_by: 'approve' },
    })
  })

  it('after a reload the brief is locked and lists the saved feature list', async () => {
    const { Floor } = await import('../App')
    render(<Floor sessionId="sess_brief" goPlatforms={() => {}} />)
    await waitFor(() => expect(screen.getByTestId('brief-feature-count')).toHaveTextContent('3 features'))
    expect(screen.getByTestId('brief-status')).toHaveTextContent('locked')
    expect(screen.getByTestId('brief-values')).toHaveTextContent(readableName(LEVEL))
    expect(screen.queryByTestId('intake-change')).toBeNull()
    expect(screen.getByTestId('brief-lock')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('brief-expand'))
    const list = screen.getByTestId('brief-features')
    expect(within(list).getByText('Berth plan')).toBeInTheDocument()
    expect(within(list).getByText('Audit')).toBeInTheDocument()
  })
})

describe('levelIntake: the Floor keeps the build level and nothing else', () => {
  it.each([
    [
      { declared: { build_level: 'a_level', vertical: 'x', country: 'NO', currency: 'NOK' }, proposal: null },
      { declared: { build_level: 'a_level' }, proposal: null, reopened: false },
    ],
    [
      { declared: { country: 'NO' }, proposal: { currency: 'NOK', build_level: 'b_level' }, reopened: true },
      { declared: { build_level: null }, proposal: { build_level: 'b_level' }, reopened: true },
    ],
    [
      { declared: { build_level: 'a_level' }, proposal: { vertical: 'x' } },
      { declared: { build_level: 'a_level' }, proposal: null, reopened: false },
    ],
  ])('%o -> %o', (raw, want) => {
    expect(levelIntake(raw as unknown as IntakeState)).toEqual(want)
  })
})

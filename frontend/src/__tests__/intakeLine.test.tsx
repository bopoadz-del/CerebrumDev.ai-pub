import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { BriefCard } from '../briefCard'
import { BuildLevelCards } from '../intakeLine'
import { BUILD_LEVELS, type IntakeState } from '../api/factory'
import floorActionSpec from '../api/floor_actions.json'

// The intake used to be one line under the chat; since PR-04 it lives in the
// "Your brief" card. The behaviour these tests pin is unchanged: the chat
// proposes, only the typed Confirm stores, the edit controls appear only on
// request, the levels come from the shared spec, and a declared intake reads
// back as declared. Only the wording moved (label and value, not one line).
// Since PR-06 "Edit brief" opens the edit sheet (onEdit) and the level is
// one option card per level there, not a select that sends set_build_level at once:
// the sheet's one Save sends it (briefSheet.test.tsx). The brief holds the
// build level and nothing else.
const [FIRST, SECOND] = BUILD_LEVELS
const name = (level: string) => level[0].toUpperCase() + level.slice(1).replace(/_/g, ' ')
function renderBrief(intake: IntakeState, onTyped = vi.fn(), onEdit = vi.fn()) {
  render(
    <BriefCard
      intake={intake}
      status={intake.proposal ? 'suggested by chat' : 'draft'}
      features={null}
      featuresApproved={false}
      onTyped={onTyped}
      onEdit={onEdit}
    />,
  )
  return onTyped
}

describe('the intake in the brief card: the chat proposes, the user confirms', () => {
  it('shows a proposal as its own strip with Confirm these, which sends the typed action', () => {
    const onTyped = renderBrief({ declared: {}, proposal: { build_level: SECOND } })
    const strip = screen.getByTestId('intake-proposal')
    expect(strip).toHaveTextContent(name(SECOND))
    // The suggestion does not replace the saved level.
    expect(screen.getByTestId('intake-declared')).toHaveTextContent('Not set: build level')
    fireEvent.click(screen.getByTestId('intake-confirm'))
    expect(onTyped).toHaveBeenLastCalledWith({ action: 'confirm_intake' })
  })

  it('has no always-visible boxes: the edit controls appear only on Edit brief', () => {
    const onEdit = vi.fn()
    const onTyped = renderBrief({ declared: {}, proposal: null }, vi.fn(), onEdit)
    expect(screen.getByTestId('intake-declared')).toHaveTextContent('Not set: build level')
    expect(screen.queryByRole('radio')).toBeNull()
    expect(screen.queryByRole('textbox')).toBeNull()
    fireEvent.click(screen.getByTestId('intake-change'))
    expect(onEdit).toHaveBeenCalledTimes(1)
    // Opening the sheet stores nothing.
    expect(onTyped).not.toHaveBeenCalled()
  })

  it('offers exactly the levels the shared spec defines, with no level preselected', () => {
    const onChange = vi.fn()
    render(<BuildLevelCards value="" onChange={onChange} />)
    const radios = screen.getAllByRole('radio') as HTMLInputElement[]
    expect(radios.map((r) => r.value)).toEqual(floorActionSpec.actions.set_build_level.value.one_of)
    expect(radios.some((r) => r.checked)).toBe(false)
    fireEvent.click(radios[0])
    expect(onChange).toHaveBeenLastCalledWith(FIRST)
  })

  it.each([FIRST, SECOND])('a saved level reads back as the user saved it (%s)', (level) => {
    renderBrief({ declared: { build_level: level }, proposal: null })
    const line = screen.getByTestId('intake-declared')
    expect(line).toHaveTextContent(name(level))
    expect(line).not.toHaveTextContent('Not set')
    expect(line).not.toHaveTextContent('·')
  })
})

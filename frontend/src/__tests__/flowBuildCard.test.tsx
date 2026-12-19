import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { FlowBuildCard } from '../flowBuildCard'

describe('FlowBuildCard', () => {
  it('renders plan_blocked with the blocked reason and restart suggestion', () => {
    render(
      <FlowBuildCard
        status={{
          ok: true,
          outcome: 'plan_blocked',
          build_id: 'b123',
          level: 'prototype',
          current_step: 5,
          blocked_reason: 'off_track',
          restart_suggestion: 'describe the bakery again',
        }}
      />,
    )
    expect(screen.getByTestId('flow-outcome')).toHaveTextContent(/blocked/i)
    expect(screen.getByTestId('flow-blocked')).toHaveTextContent('off_track')
    expect(screen.getByTestId('flow-restart')).toHaveTextContent('describe the bakery again')
    expect(screen.getByTestId('flow-step')).toHaveTextContent('Step 5 of 9')
  })

  it('renders store_green with the gate and QA round', () => {
    render(
      <FlowBuildCard
        status={{
          ok: true,
          outcome: 'store_green',
          build_id: 'b123',
          gate: { status: 'STORE_GREEN' },
          qa_round: { status: 'PASS', grader: 'PASS' },
        }}
      />,
    )
    expect(screen.getByTestId('flow-outcome')).toHaveTextContent(/Store green/)
    expect(screen.getByTestId('flow-gate')).toHaveTextContent('STORE_GREEN')
    expect(screen.getByTestId('flow-qa')).toHaveTextContent('QA round PASS')
  })

  it('renders held_qa and an error marker', () => {
    render(
      <FlowBuildCard
        status={{
          ok: true,
          outcome: 'held_qa',
          build_id: 'b123',
          error: { error: 'FlowError', message: 'something failed' },
        }}
      />,
    )
    expect(screen.getByTestId('flow-outcome')).toHaveTextContent(/held/i)
    expect(screen.getByTestId('flow-error')).toHaveTextContent('something failed')
  })

  it.each([
    [['Your test_command ["pytest"] ran once in the Factory\'s clean process and exited 4 after 1.2 seconds.'], 'Start again'],
    [['These files of the approved plan\'s file manifest are not on disk: app/main.py.', 'close declaration not accepted: no close declaration'], 'Restart'],
  ])('renders not_built with the facts of its last round and the restart offer', (reasons, restart) => {
    render(
      <FlowBuildCard
        status={{ ok: true, outcome: 'not_built', build_id: 'b9', build_reasons: reasons, restart_suggestion: restart }}
      />,
    )
    expect(screen.getByTestId('flow-outcome')).toHaveTextContent(/did not close/i)
    const items = screen.getByTestId('flow-build-reasons').querySelectorAll('li')
    expect(Array.from(items).map((li) => li.textContent)).toEqual(reasons)
    expect(screen.getByTestId('flow-restart')).toHaveTextContent(restart)
  })
})

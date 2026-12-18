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
})

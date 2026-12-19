/**
 * The FLOW build card (ruling 1): renders the new engine's real vocabulary —
 * outcome running | plan_blocked | held_qa | not_built | not_ready | store_green, the QA
 * round PASS | RETRY | HOLD, tester/grader PASS | FAIL, gate STORE_GREEN |
 * NOT_READY — plus the blocked reason and the current step (1-9).
 *
 * It never maps these onto the old failed/succeeded states: plan_blocked and
 * held_qa are user-actionable distinct states.
 */
import type { FlowStatus } from './api/factory'

const OUTCOME_SENTENCE: Record<string, string> = {
  not_started: 'No flow build has started for this session yet.',
  running: 'The flow Factory is building your platform.',
  plan_blocked: 'The plan review blocked this build — revise the brief, then restart.',
  held_qa: 'The build was held after the QA rounds — the specific reasons are below.',
  not_built: 'The build did not close in its last round, so it was not tested — the facts of that round are below.',
  not_ready: 'The build did not pass the Store gate — see the failed checks below.',
  store_green: 'Store green — the build passed the Store gate and is ready.',
}

export function FlowBuildCard({ status }: { status: FlowStatus }) {
  const outcome = status.outcome || 'not_started'
  return (
    <section className="flow-build-card" data-testid="flow-build-card">
      <h3>Flow build</h3>
      <p data-testid="flow-outcome">{OUTCOME_SENTENCE[outcome] ?? outcome}</p>
      {status.build_id && <p data-testid="flow-build-id">Build {status.build_id}</p>}
      {status.level && <p data-testid="flow-level">Level: {status.level}</p>}
      {typeof status.current_step === 'number' && status.current_step > 0 && (
        <p data-testid="flow-step">Step {status.current_step} of 9</p>
      )}
      {status.blocked_reason && <p data-testid="flow-blocked">Blocked: {status.blocked_reason}</p>}
      {status.build_reasons && status.build_reasons.length > 0 && (
        <ul data-testid="flow-build-reasons">
          {status.build_reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      )}
      {status.restart_suggestion && (
        <p data-testid="flow-restart">Suggestion: {status.restart_suggestion}</p>
      )}
      {status.qa_round && (
        <p data-testid="flow-qa">
          QA round {String(status.qa_round.status ?? '')} — verifier{' '}
          {String(status.qa_round.grader ?? '—')}
        </p>
      )}
      {status.gate && <p data-testid="flow-gate">Store gate: {String(status.gate.status ?? '')}</p>}
      {status.error && (
        <p data-testid="flow-error" role="alert">
          {status.error.error}: {status.error.message}
        </p>
      )}
    </section>
  )
}

/**
 * The flow build's brief and the Architect's order, in the blueprint card's
 * own layout and classes (``blueprint-card``, ``bp-header``, ``bp-summary``,
 * ``bp-caps``, ``bp-strategy``), read-only.
 *
 * The flow chat drafts a brief (step 1); after Approve the Architect writes
 * its order (step 2: the product name, a summary and the capabilities, each
 * marked as the user's or the Architect's own, with the building blocks it
 * uses). The flow has no route to tick a capability out or to refine the
 * draft, so this card draws no such control. Every label is read from
 * flowStepNames.json.
 */
import type { FlowChatBrief, FlowOrder } from './api/factory'
import { FLOW_WORDS, fill, type FlowWords } from './flowStepNames'
import { levelWord } from './stepNames'
import { humanizeProductId } from './productDisplay'

/** The chat's brief: the level, the features and answers, what is left out. */
export function FlowBriefCard({
  brief,
  words = FLOW_WORDS,
}: {
  brief: FlowChatBrief
  words?: FlowWords
}) {
  const b = words.blueprint
  const features = (brief.features ?? []).map((f) => (f.text ?? '').trim()).filter(Boolean)
  const answers = (brief.answers ?? []).map((a) => (a.text ?? '').trim()).filter(Boolean)
  const left = (brief.out_of_scope ?? []).map((o) => (o.text ?? '').trim()).filter(Boolean)
  return (
    <div className="blueprint-card" data-testid="flow-brief-card">
      <div className="bp-header">
        <strong>{b.brief_title}</strong>
        {levelWord(brief.level) ? (
          <span className="bp-vertical" data-testid="flow-brief-level">
            {levelWord(brief.level)}
          </span>
        ) : null}
      </div>
      {features.length > 0 && (
        <>
          <h4>{fill(b.features, { n: features.length })}</h4>
          <ul className="bp-caps" data-testid="flow-brief-features">
            {features.map((text, i) => (
              <li key={'f' + i}>{text}</li>
            ))}
          </ul>
        </>
      )}
      {answers.length > 0 && (
        <>
          <h4>{b.answers}</h4>
          <ul className="bp-caps" data-testid="flow-brief-answers">
            {answers.map((text, i) => (
              <li key={'a' + i}>{text}</li>
            ))}
          </ul>
        </>
      )}
      {left.length > 0 && (
        <p className="bp-summary dim" data-testid="flow-brief-out-of-scope">
          {b.not_included}: {left.join('; ')}
        </p>
      )}
    </div>
  )
}

/** The Architect's order (step 2): what will be built, capability by capability. */
export function FlowOrderCard({ order, words = FLOW_WORDS }: { order: FlowOrder; words?: FlowWords }) {
  const b = words.blueprint
  const origin = b.origin as Record<string, string>
  const usage = b.usage as Record<string, string>
  const caps = order.capabilities ?? []
  return (
    <div className="blueprint-card" data-testid="flow-order-card">
      <div className="bp-header">
        <strong data-testid="flow-order-name">{order.product_name}</strong>
        {levelWord(order.level) ? <span className="bp-vertical">{levelWord(order.level)}</span> : null}
      </div>
      <p className="bp-summary dim">{b.order_title}</p>
      {order.summary ? <p className="bp-summary">{order.summary}</p> : null}
      <h4>{fill(b.capabilities, { n: caps.length })}</h4>
      <ul className="bp-caps" data-testid="flow-order-caps">
        {caps.map((c) => {
          const kinds = Array.from(new Set((c.blocks ?? []).map((blk) => blk.usage))).filter((u) => usage[u])
          return (
            <li key={c.id} data-testid="flow-order-cap" data-origin={c.origin}>
              <div className="bp-cap-head">
                <span className="bp-cap-id">{humanizeProductId(c.id)}</span>
                {origin[c.origin] ? <span className={'bp-strategy ' + c.origin}>{origin[c.origin]}</span> : null}
                {kinds.map((u) => (
                  <span key={u} className={'bp-strategy ' + u}>
                    {usage[u]}
                  </span>
                ))}
              </div>
              <p className="bp-cap-desc">{c.description}</p>
            </li>
          )
        })}
      </ul>
      {(order.unassigned_requirements ?? []).length > 0 && (
        <p className="bp-summary dim" data-testid="flow-order-unassigned">
          {b.unassigned}: {(order.unassigned_requirements ?? []).join('; ')}
        </p>
      )}
      {(order.out_of_scope ?? []).length > 0 && (
        <p className="bp-summary dim" data-testid="flow-order-out-of-scope">
          {b.not_included}: {(order.out_of_scope ?? []).join('; ')}
        </p>
      )}
    </div>
  )
}

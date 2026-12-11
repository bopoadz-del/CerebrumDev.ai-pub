import { useEffect, useId, useRef, useState } from 'react'
import type { IntakeFields } from './api/factory'
import { BuildLevelCards } from './intakeLine'

/** What one Save sends: the build level the sheet holds. */
export interface BriefAnswers {
  build_level: string
}

/** The answer a sheet holds, and whether it differs from the saved one. */
export function checkDraft(level: string, initial: IntakeFields): { answers: BriefAnswers; changed: boolean } {
  return { answers: { build_level: level }, changed: level !== (initial.build_level ?? '') }
}

const FOCUSABLE =
  'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [href]'

/**
 * The edit-brief sheet: a bottom sheet on phones, a centred dialog from
 * 768px. The brief holds the build level: one option card per level with the
 * server's sentence. Save sends the level in one request; Cancel sends
 * nothing. After a stopped build (the intake reopened) Save also tries again.
 */
export function BriefSheet({
  initial,
  resume,
  busy,
  error,
  onSave,
  onClose,
}: {
  /** The level to start from: saved, with the one waiting for Save on top. */
  initial: IntakeFields
  /** The intake was reopened after a stopped build: Save resumes it. */
  resume?: boolean
  busy?: boolean
  /** The server's refusal of the last Save, shown in the sheet. */
  error?: string | null
  onSave: (answers: BriefAnswers) => void
  onClose: () => void
}) {
  const titleId = useId()
  const sheetRef = useRef<HTMLDivElement>(null)
  const [level, setLevel] = useState<string>(() => initial.build_level ?? '')
  const { answers, changed } = checkDraft(level, initial)
  const reason = busy ? null : !changed ? 'Nothing changed yet.' : null
  const canSave = !busy && changed

  // Focus moves into the sheet on open and back to the opener on close.
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null
    sheetRef.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus()
    return () => opener?.focus?.()
  }, [])

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      onClose()
      return
    }
    if (e.key !== 'Tab' || !sheetRef.current) return
    const items = Array.from(sheetRef.current.querySelectorAll<HTMLElement>(FOCUSABLE))
    if (items.length === 0) return
    const first = items[0]
    const last = items[items.length - 1]
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault()
      last.focus()
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault()
      first.focus()
    }
  }

  return (
    <div className="sheet-layer">
      <div className="sheet-backdrop" aria-hidden="true" onClick={onClose} />
      <div
        className="sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="brief-sheet"
        ref={sheetRef}
        onKeyDown={onKeyDown}
      >
        <div className="sheet-head">
          <h2 className="sheet-title" id={titleId}>
            Your brief
          </h2>
          <button type="button" className="quiet icon-button" aria-label="Close" onClick={onClose}>
            ×
          </button>
        </div>
        <div className="sheet-body">
          <BuildLevelCards value={level} disabled={busy} onChange={setLevel} />
          {error && (
            <p className="field-error" role="alert" data-testid="sheet-refused">
              {error}
            </p>
          )}
        </div>
        <div className="sheet-foot">
          <button type="button" className="ghost" onClick={onClose}>
            Cancel
          </button>
          <div className="sheet-save">
            <button
              type="button"
              data-testid="brief-save"
              disabled={!canSave}
              onClick={() => canSave && onSave(answers)}
            >
              {busy ? 'Saving…' : resume ? 'Save and try again' : 'Save'}
            </button>
            {resume && !reason && (
              <span className="button-sub">Resumes this build with the new answers.</span>
            )}
            {reason && (
              <span className="button-sub" data-testid="brief-save-reason">
                {reason}
              </span>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

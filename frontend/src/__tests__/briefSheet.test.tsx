/**
 * The edit-brief sheet. The brief holds the build level and nothing else: one
 * option card per level from the shared action spec; Save sends the level in
 * one request; Cancel sends nothing; the card shows only what the server
 * returned. All values below are invented test data.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { BUILD_LEVELS } from '../api/factory'
import { readableName } from '../briefCard'
import { BriefSheet, checkDraft } from '../briefSheet'

const getMock = vi.fn()
const intakeMock = vi.fn()
const sessionStateMock = vi.fn()
const getHealthMock = vi.fn()

vi.mock('../api/factory', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/factory')>()
  return {
    ...actual,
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

const [FIRST, SECOND] = BUILD_LEVELS
const LAST = BUILD_LEVELS[BUILD_LEVELS.length - 1]

function sheet(props: Partial<Parameters<typeof BriefSheet>[0]> = {}) {
  const onSave = vi.fn()
  const onClose = vi.fn()
  render(<BriefSheet initial={{ build_level: FIRST }} onSave={onSave} onClose={onClose} {...props} />)
  return { onSave, onClose }
}

describe('BriefSheet', () => {
  it('shows one level card per level, with the saved one checked, and no other field', () => {
    sheet()
    const dialog = screen.getByRole('dialog', { name: 'Your brief' })
    expect(within(dialog).getAllByRole('radio')).toHaveLength(BUILD_LEVELS.length)
    expect(within(dialog).getByRole('radio', { name: new RegExp(readableName(FIRST)) })).toBeChecked()
    expect(within(dialog).queryByLabelText('Country')).toBeNull()
    expect(within(dialog).queryByLabelText('Currency')).toBeNull()
    expect(within(dialog).queryAllByRole('textbox')).toHaveLength(0)
  })

  it.each([SECOND, LAST])('Save sends one request with the picked level (%s)', (level) => {
    const { onSave } = sheet()
    fireEvent.click(screen.getByRole('radio', { name: new RegExp(readableName(level)) }))
    fireEvent.click(screen.getByTestId('brief-save'))
    expect(onSave).toHaveBeenCalledTimes(1)
    expect(onSave).toHaveBeenCalledWith({ build_level: level })
  })

  it.each(['Cancel', 'Close'])('%s sends nothing and closes', (name) => {
    const { onSave, onClose } = sheet()
    fireEvent.click(screen.getByRole('radio', { name: new RegExp(readableName(SECOND)) }))
    fireEvent.click(screen.getByRole('button', { name }))
    expect(onSave).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Escape closes the sheet and sends nothing', () => {
    const { onSave, onClose } = sheet()
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(onSave).not.toHaveBeenCalled()
  })

  it.each([
    [false, 'Save', 'Nothing changed yet.'],
    [true, 'Save and try again', 'Nothing changed yet.'],
  ])('with nothing changed Save waits and says why (resume %s)', (resume, label, reason) => {
    sheet({ resume })
    expect(screen.getByTestId('brief-save')).toHaveTextContent(label)
    expect(screen.getByTestId('brief-save')).toBeDisabled()
    expect(screen.getByTestId('brief-save-reason')).toHaveTextContent(reason)
  })

  it('with no level saved and none picked, Save waits', () => {
    sheet({ initial: {} })
    expect(screen.getAllByRole('radio').filter((r) => (r as HTMLInputElement).checked)).toHaveLength(0)
    expect(screen.getByTestId('brief-save')).toBeDisabled()
  })

  it('shows the server refusal inside the sheet', () => {
    sheet({ error: 'The blueprint is approved: nothing was changed.' })
    expect(screen.getByTestId('sheet-refused')).toHaveTextContent('nothing was changed')
  })
})

describe('checkDraft', () => {
  it.each([
    [FIRST, { build_level: FIRST }, false],
    [SECOND, { build_level: FIRST }, true],
    [FIRST, {}, true],
    ['', {}, false],
  ])('level %s against %j: changed %s', (level, initial, changed) => {
    expect(checkDraft(level, initial)).toEqual({ answers: { build_level: level }, changed })
  })
})

describe('the Floor: suggest, change, save', () => {
  const fetchMock = vi.fn()
  beforeEach(() => {
    getMock.mockReset()
    intakeMock.mockReset()
    sessionStateMock.mockReset()
    getHealthMock.mockReset()
    fetchMock.mockReset()
    getHealthMock.mockResolvedValue({ factory_code_cli: { available: true, credentials_file_present: true } })
    getMock.mockResolvedValue({ session_id: 'sess_sheet' })
    sessionStateMock.mockResolvedValue({ chat_history: [{ role: 'user', content: 'A ledger for dock bookings.' }] })
    intakeMock.mockResolvedValue({ intake: { declared: {}, proposal: { build_level: FIRST } } })
  })

  it.each([SECOND, LAST])(
    'one request carries the level and Confirm; the card shows the server reply (%s)',
    async (level) => {
      fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
        const sent = JSON.parse(String(init?.body))
        const intake = { declared: { build_level: sent.build_level }, proposal: null }
        const body =
          `event: intake\ndata: ${JSON.stringify(JSON.stringify(intake))}\n\n` +
          `event: info\ndata: ${JSON.stringify(JSON.stringify({ ok: true, summary: 'Saved.' }))}\n\n` +
          'event: done\ndata: \n\n'
        return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
      })
      vi.stubGlobal('fetch', fetchMock)
      const { Floor } = await import('../App')
      render(<Floor sessionId="sess_sheet" goPlatforms={() => {}} />)
      await waitFor(() => expect(screen.getByTestId('intake-proposal')).toBeInTheDocument())
      fireEvent.click(screen.getByTestId('intake-change'))
      const dialog = screen.getByRole('dialog', { name: 'Your brief' })
      // Pre-filled with the suggestion.
      expect(within(dialog).getByRole('radio', { name: new RegExp(readableName(FIRST)) })).toBeChecked()
      fireEvent.click(within(dialog).getByRole('radio', { name: new RegExp(readableName(level)) }))
      fireEvent.click(within(dialog).getByTestId('brief-save'))
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      const chats = fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/chat'))
      expect(chats).toHaveLength(1)
      expect(JSON.parse(String(chats[0][1]?.body))).toEqual({
        message: '',
        action: 'confirm_intake',
        build_level: level,
      })
      expect(screen.getByTestId('brief-values')).toHaveTextContent(readableName(level))
      vi.unstubAllGlobals()
    },
  )
})

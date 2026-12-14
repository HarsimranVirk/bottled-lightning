/** Review deck behaviour: legacy card fields, tallies, buttons, replay and links. */

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { JSX } from 'react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'

import type { ItemDetail, ItemRow, JobView, WorkflowFieldView } from '../api'
import { DecisionDeck } from './DecisionDeck'

const FIELDS: WorkflowFieldView[] = [
  { key: 'loan_amount', label: 'Loan Amount', valueType: 'amount', required: false, targets: [] },
  { key: 'tenure', label: 'Tenure', valueType: 'months', required: false, targets: [] },
]

const LIST_URL = 'https://hffc.lightning.force.com/lightning/o/Consumer_Loan_Deviation__c/list'

function row(key: string, overrides: Partial<ItemRow> = {}): ItemRow {
  return {
    key,
    status: 'ready',
    present: true,
    epoch: 1,
    recordUrl: null,
    approvedAt: '4/11/2026 6:46 pm',
    reason: null,
    fields: {
      loan_amount: {
        extracted: '13,00,000',
        lastSynced: '13,00,000',
        proposed: null,
        applied: null,
        status: 'extracted',
      },
      tenure: {
        extracted: '240',
        lastSynced: '240',
        proposed: null,
        applied: null,
        status: 'extracted',
      },
    },
    decision: null,
    activeJob: null,
    ...overrides,
  }
}

function deckProps(overrides: Partial<Parameters<typeof DecisionDeck>[0]> = {}) {
  const rows = overrides.rows ?? [row('Deviation-1-1'), row('Deviation-2-2')]
  return {
    rows,
    pickerRows: rows,
    selection: [],
    onSelection: vi.fn(),
    fields: FIELDS,
    terminalLabels: {},
    detail: null,
    tally: { accept: 1, skip: 2, pending: rows.length },
    error: null,
    announcement: '',
    listUrl: LIST_URL,
    onDecide: vi.fn(async () => true),
    onReplay: vi.fn(),
    replaying: false,
    onRetryExtraction: vi.fn(),
    retrying: false,
    replacement: null,
    onClearReplacement: vi.fn(),
    onHistory: vi.fn(),
    onRefresh: vi.fn(),
    refreshing: false,
    ...overrides,
  }
}

const EXTRACTION_JOB: JobView = {
  id: 7,
  workflow: 'deviations_z02',
  item: 'Deviation-1-1',
  kind: 'extract',
  status: 'queued',
  attempts: 0,
  createdAt: '2026-11-04T18:00:00Z',
}

function detail(overrides: Partial<ItemDetail> = {}): ItemDetail {
  return {
    ...row('Deviation-1-1'),
    attributes: {},
    refs: [],
    edits: [],
    decisions: [],
    extractionRetryable: false,
    extractionJob: null,
    ...overrides,
  }
}

/** Mimics the page: checking a card makes it the one under review. */
function PinningHarness(): JSX.Element {
  const rows = [row('Deviation-1-1'), row('Deviation-2-2'), row('Deviation-3-3')]
  const [selection, setSelection] = useState<string[]>([])
  const ordered =
    selection.length === 0
      ? rows
      : [
          ...rows.filter((item) => item.key === selection[0]),
          ...rows.filter((item) => item.key !== selection[0]),
        ]
  return (
    <DecisionDeck
      {...deckProps({
        rows: ordered,
        pickerRows: rows,
        selection,
        onSelection: setSelection,
        tally: { accept: 0, skip: 0, pending: rows.length },
      })}
    />
  )
}

describe('DecisionDeck', () => {
  it('moves a checked deviation to the top of the deck immediately', async () => {
    const user = userEvent.setup()
    render(<PinningHarness />)

    expect(screen.getByText('next up: Deviation-2-2')).toBeInTheDocument()

    await user.click(screen.getByRole('combobox', { name: 'Find and pin deviations' }))
    await user.click(screen.getByRole('option', { name: 'Deviation-3-3' }))

    expect(screen.getByText('next up: Deviation-1-1')).toBeInTheDocument()
    expect(screen.getByText('3 to review')).toBeInTheDocument()
  })

  it('hides the picker when the deck is complete', () => {
    render(<DecisionDeck {...deckProps({ rows: [], tally: { accept: 1, skip: 0, pending: 0 } })} />)
    expect(
      screen.queryByRole('combobox', { name: 'Find and pin deviations' }),
    ).not.toBeInTheDocument()
  })

  it('renders the tallies, approval date and top card values', () => {
    render(<DecisionDeck {...deckProps()} />)
    expect(screen.getByText('1 accepted')).toBeInTheDocument()
    expect(screen.getByText('2 skipped')).toBeInTheDocument()
    expect(screen.getByText('2 to review')).toBeInTheDocument()
    expect(screen.getByText('SF approval date: 4/11/2026 6:46 pm')).toBeInTheDocument()
    expect(screen.getByText('Deviation-1-1')).toBeInTheDocument()
    expect(screen.getAllByDisplayValue('13,00,000').length).toBeGreaterThan(0)
    expect(screen.getByText('next up: Deviation-2-2')).toBeInTheDocument()
  })

  it('offers a retry only when allowed and disables it while one runs', async () => {
    const user = userEvent.setup()
    const onRetryExtraction = vi.fn()
    const { rerender } = render(
      <DecisionDeck {...deckProps({ detail: detail(), onRetryExtraction })} />,
    )
    expect(
      screen.queryByRole('button', { name: 'Retry extraction' }),
    ).not.toBeInTheDocument()

    rerender(
      <DecisionDeck
        {...deckProps({
          detail: detail({ extractionRetryable: true }),
          onRetryExtraction,
        })}
      />,
    )
    await user.click(screen.getByRole('button', { name: 'Retry extraction' }))
    expect(onRetryExtraction).toHaveBeenCalledWith('Deviation-1-1')

    rerender(
      <DecisionDeck
        {...deckProps({
          detail: detail({ extractionRetryable: true, extractionJob: EXTRACTION_JOB }),
          onRetryExtraction,
        })}
      />,
    )
    expect(screen.getByRole('button', { name: 'Retry extraction' })).toBeDisabled()
    expect(
      screen.getByText('Retrying extraction — this can take a minute.'),
    ).toBeInTheDocument()
  })

  it('explains a missing page instead of rendering an empty link', () => {
    render(
      <DecisionDeck
        {...deckProps({
          detail: detail({
            refs: [
              { kind: 'opportunity', name: 'Opp 1', url: 'https://e/opp', state: 'found' },
              {
                kind: 'collateral',
                name: '',
                url: '',
                state: 'unresolved',
                reason: "Couldn't open the collateral list",
              },
            ],
          }),
        })}
      />,
    )
    expect(screen.getByRole('link', { name: /Opp 1/ })).toBeInTheDocument()
    expect(screen.getByText("Couldn't open the collateral list")).toBeInTheDocument()
  })

  it('renders the active card supplied by the page queue', () => {
    const { rerender } = render(<DecisionDeck {...deckProps()} />)
    expect(screen.getByText('Deviation-1-1')).toBeInTheDocument()

    rerender(
      <DecisionDeck
        {...deckProps({
          rows: [row('Deviation-0-0'), row('Deviation-1-1'), row('Deviation-2-2')],
        })}
      />,
    )

    expect(screen.getByText('Deviation-0-0')).toBeInTheDocument()
    expect(screen.getByText('next up: Deviation-1-1')).toBeInTheDocument()
  })

  it('does not carry a previous deviation’s draft or detail into the next card', async () => {
    const user = userEvent.setup()
    const previous = row('Deviation-1-1')
    const active = row('Deviation-2-2', {
      fields: {
        loan_amount: {
          extracted: '25,00,000',
          lastSynced: '25,00,000',
          proposed: null,
          applied: null,
          status: 'extracted',
        },
        tenure: {
          extracted: '180',
          lastSynced: '180',
          proposed: null,
          applied: null,
          status: 'extracted',
        },
      },
    })
    const props = deckProps({
      rows: [previous, active],
      detail: detail({
        attributes: { description: 'Previous deviation description' },
      }),
    })
    const { rerender } = render(
      <DecisionDeck
        {...props}
      />,
    )
    await user.clear(screen.getByLabelText('Loan Amount'))
    await user.type(screen.getByLabelText('Loan Amount'), '1500000')

    rerender(
      <DecisionDeck
        {...deckProps({
          rows: [active],
          detail: detail({
            attributes: { description: 'Previous deviation description' },
          }),
        })}
      />,
    )
    expect(screen.getByDisplayValue('25,00,000')).toBeInTheDocument()
    expect(screen.getByDisplayValue('180')).toBeInTheDocument()
    expect(screen.getByText('loading description…')).toBeInTheDocument()
    expect(screen.queryByText('Previous deviation description')).not.toBeInTheDocument()
  })

  it('does not confirm an explicit skip after replacement', async () => {
    const user = userEvent.setup()
    const onDecide = vi.fn(async () => true)
    render(
      <DecisionDeck
        {...deckProps({
          rows: [row('Deviation-2-2')],
          replacement: { from: 'Deviation-1-1', to: 'Deviation-2-2' },
          onDecide,
        })}
      />,
    )

    await user.click(screen.getByRole('button', { name: /Skip/ }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(onDecide).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'Deviation-2-2' }),
      'reject',
      {},
    )
  })

  it('requires confirmation after a replacement and can review or proceed', async () => {
    const user = userEvent.setup()
    const onDecide = vi.fn(async () => true)
    render(
      <DecisionDeck
        {...deckProps({
          rows: [row('Deviation-2-2')],
          replacement: { from: 'Deviation-1-1', to: 'Deviation-2-2' },
          onDecide,
        })}
      />,
    )

    expect(screen.getByText('Deviation-2-2').closest('.deck-card-wrap')).toHaveClass(
      'deck-card-highlight',
    )
    const amount = screen.getByLabelText('Loan Amount')
    await user.clear(amount)
    await user.type(amount, '1500000')
    await user.click(screen.getByRole('button', { name: /Accept/ }))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(onDecide).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: 'Review Again' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByDisplayValue('13,00,000')).toBeInTheDocument()

    await user.clear(screen.getByLabelText('Loan Amount'))
    await user.type(screen.getByLabelText('Loan Amount'), '1600000')
    await user.click(screen.getByRole('button', { name: /Accept/ }))
    await user.click(screen.getByRole('button', { name: 'Proceed' }))
    expect(onDecide).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'Deviation-2-2' }),
      'accept',
      expect.objectContaining({ loan_amount: '16,00,000' }),
    )
  })

  it('labels the deck refresh by context', () => {
    render(<DecisionDeck {...deckProps()} />)
    expect(screen.getByRole('button', { name: 'Reload deck' })).toBeInTheDocument()
  })

  it('shows the missing approval date instead of hiding the line', () => {
    render(<DecisionDeck {...deckProps({ rows: [row('Deviation-1-1', { approvedAt: null })] })} />)
    expect(screen.getByText('SF approval date: —')).toBeInTheDocument()
  })

  it('opens the absolute Salesforce record URL and has no Details button', () => {
    const rows = [
      row('Deviation-1-1', { recordUrl: '/lightning/r/a2fS2000000fR5tIAE/view' }),
    ]
    render(<DecisionDeck {...deckProps({ rows })} />)
    const link = screen.getByRole('link', { name: /Deviation-1-1/ })
    expect(link).toHaveAttribute(
      'href',
      'https://hffc.lightning.force.com/lightning/r/a2fS2000000fR5tIAE/view',
    )
    expect(screen.queryByRole('button', { name: 'Details' })).not.toBeInTheDocument()
  })

  it('accepts with the corrected field values', async () => {
    const user = userEvent.setup()
    const onDecide = vi.fn(async () => true)
    render(<DecisionDeck {...deckProps({ onDecide })} />)

    const amount = screen.getByLabelText('Loan Amount')
    await user.clear(amount)
    await user.type(amount, '1500000')
    await user.click(screen.getByRole('button', { name: /Accept/ }))

    expect(onDecide).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'Deviation-1-1' }),
      'accept',
      expect.objectContaining({ loan_amount: '15,00,000', tenure: '240' }),
    )
  })

  it('skips with the Skip button', async () => {
    const user = userEvent.setup()
    const onDecide = vi.fn(async () => true)
    render(<DecisionDeck {...deckProps({ onDecide })} />)

    await user.click(screen.getByRole('button', { name: /Skip/ }))
    expect(onDecide).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'Deviation-1-1' }),
      'reject',
      {},
    )
  })

  it('does not advertise or display keyboard shortcuts', () => {
    render(<DecisionDeck {...deckProps()} />)
    const skip = screen.getByRole('button', { name: /Skip/ })
    const accept = screen.getByRole('button', { name: /Accept/ })
    expect(skip).not.toHaveAttribute('aria-keyshortcuts')
    expect(accept).not.toHaveAttribute('aria-keyshortcuts')
    expect(skip).not.toHaveTextContent('Shift+')
    expect(accept).not.toHaveTextContent('Shift+')
  })

  it('does not decide when an arrow shortcut is pressed', async () => {
    const user = userEvent.setup()
    const onDecide = vi.fn(async () => true)
    render(<DecisionDeck {...deckProps({ onDecide })} />)

    await user.keyboard('{Shift>}{ArrowRight}{/Shift}')
    await user.keyboard('{Shift>}{ArrowLeft}{/Shift}')
    expect(onDecide).not.toHaveBeenCalled()
  })

  it('allows a decision when only some values are present', () => {
    const rows = [
      row('Deviation-1-1', {
        fields: {
          loan_amount: {
            extracted: null,
            lastSynced: null,
            proposed: null,
            applied: null,
            status: 'extracted',
          },
          tenure: {
            extracted: null,
            lastSynced: null,
            proposed: null,
            applied: null,
            status: 'extracted',
          },
        },
      }),
    ]
    render(<DecisionDeck {...deckProps({ rows })} />)
    expect(screen.queryByText(/values are missing/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Accept/ })).toBeEnabled()
    expect(screen.getByRole('button', { name: /Skip/ })).toBeEnabled()
  })

  it('keeps the card when a decision fails', () => {
    render(<DecisionDeck {...deckProps({ error: 'item is submitting and not decidable' })} />)
    expect(screen.getByText('item is submitting and not decidable')).toBeInTheDocument()
    expect(screen.getByText('Deviation-1-1')).toBeInTheDocument()
  })

  it('shows the completion card and replays skipped decisions', async () => {
    const user = userEvent.setup()
    const onReplay = vi.fn()
    render(
      <DecisionDeck
        {...deckProps({ rows: [], tally: { accept: 4, skip: 2, pending: 0 }, onReplay })}
      />,
    )
    expect(screen.getByText('Deck complete 🎉')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /Replay skipped \(2\)/ }))
    expect(onReplay).toHaveBeenCalled()
  })
})

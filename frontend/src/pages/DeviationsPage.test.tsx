/** Deviations Z02 deck page: a retried card returns at the back without popping in front. */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { JSX } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { ItemRow, ItemsPage } from '../api'
import { DeviationsPage } from './DeviationsPage'

const mocks = vi.hoisted(() => {
  const workflow = {
    name: 'deviations_z02',
    label: 'Deviations Z02',
    route: '/api/deviations',
    listUrl: null,
    fields: [],
    refKinds: [],
    terminalLabels: {},
  }
  const items = {
    data: {
      workflow: 'deviations_z02',
      count: 0,
      total: 0,
      rows: [] as ItemRow[],
    },
  }
  const retryExtraction = {
    isPending: false,
    mutate: vi.fn(),
  }
  return { workflow, items, retryExtraction }
})

vi.mock('../queries', () => ({
  EMPTY_HISTORY_FILTERS: {},
  useWorkflows: () => ({ isLoading: false, data: [mocks.workflow] }),
  useSync: () => ({ data: null }),
  useItems: () => mocks.items,
  useHistory: () => ({ data: undefined }),
  useHistoryItem: () => ({ data: undefined }),
  useItem: () => ({ data: undefined, error: null }),
  useDecideDecision: () => ({ mutateAsync: vi.fn() }),
  usePatchFields: () => ({ mutateAsync: vi.fn() }),
  useUndoDecision: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSubmitJob: () => ({ mutateAsync: vi.fn() }),
  useRetryExtraction: () => mocks.retryExtraction,
}))

vi.mock('../components/DecisionDeck', () => ({
  DecisionDeck: ({
    rows,
    replacement,
    onRetryExtraction,
  }: {
    rows: { key: string }[]
    replacement: { from: string; to: string } | null
    onRetryExtraction: (key: string) => void
  }) => (
    <div>
      <output data-testid="order">{rows.map((row) => row.key).join(',')}</output>
      <output data-testid="replacement">
        {replacement === null ? 'none' : `${replacement.from}->${replacement.to}`}
      </output>
      <button
        onClick={() => {
          const head = rows[0]
          if (head !== undefined) onRetryExtraction(head.key)
        }}
      >
        Retry
      </button>
    </div>
  ),
}))

function item(key: string, overrides: Partial<ItemRow> = {}): ItemRow {
  return {
    key,
    status: 'ready',
    present: true,
    epoch: 1,
    fields: {},
    ...overrides,
  }
}

function page(rows: ItemRow[]): ItemsPage {
  return {
    workflow: 'deviations_z02',
    count: rows.length,
    total: rows.length,
    rows,
  }
}

const queryClient = new QueryClient()

function renderPage(): JSX.Element {
  return (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/deviations-z02']}>
        <DeviationsPage />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('DeviationsPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.items.data = page([
      item('Deviation-1', { status: 'needs_review' }),
      item('Deviation-2'),
    ])
  })

  it('keeps a returning retried card at the back while the operator reviews the next card', async () => {
    const user = userEvent.setup()
    const view = render(renderPage())
    expect(screen.getByTestId('order')).toHaveTextContent('Deviation-1,Deviation-2')

    mocks.retryExtraction.mutate.mockImplementation(
      (_variables: unknown, options?: { onSuccess?: () => void }) => {
        mocks.items.data = page([
          item('Deviation-2'),
          item('Deviation-1', {
            status: 'needs_review',
            activeJob: {
              id: 7,
              workflow: 'deviations_z02',
              item: 'Deviation-1',
              kind: 'extract',
              status: 'queued',
              attempts: 0,
              createdAt: '2026-11-04T18:00:00Z',
            },
          }),
        ])
        options?.onSuccess?.()
      },
    )

    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(screen.getByTestId('order')).toHaveTextContent('Deviation-2')
    expect(screen.getByTestId('replacement')).toHaveTextContent('none')

    mocks.items.data = page([
      item('Deviation-2'),
      item('Deviation-1', { status: 'needs_review' }),
    ])
    view.rerender(renderPage())

    expect(screen.getByTestId('order')).toHaveTextContent('Deviation-2,Deviation-1')
    expect(screen.getByTestId('replacement')).toHaveTextContent('none')
  })
})

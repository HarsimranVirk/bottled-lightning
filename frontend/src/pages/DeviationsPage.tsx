/**
 * The Deviations Z02 tab: the review deck and the accepted-deviations history.
 * The list/search view was removed — the deck is the working surface, history is the
 * record of what the deck approved.
 */

import type { JSX } from 'react'
import {
  Banner,
  BannerContent,
  FlexLayout,
  H1,
  Spinner,
  Text,
  ToggleButton,
  ToggleButtonGroup,
} from '@salt-ds/core'
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'

import { api } from '../api'
import type { DecisionKind, ItemRow } from '../api'
import { DecisionDeck } from '../components/DecisionDeck'
import { HistoryTable } from '../components/HistoryTable'
import { ItemDrawer } from '../components/ItemDrawer'
import {
  DECIDABLE_STATUSES,
  deckRowIdentity,
  isDeckRow,
  isReturnedRow,
} from '../deck'
import { acceptAndSubmit } from '../submit'
import type { HistoryFilters } from '../queries'
import {
  EMPTY_HISTORY_FILTERS,
  useDecideDecision,
  useHistory,
  useHistoryItem,
  useItem,
  useItems,
  usePatchFields,
  useRetryExtraction,
  useSubmitJob,
  useSync,
  useUndoDecision,
  useWorkflows,
} from '../queries'

const Z02_WORKFLOW = 'deviations_z02'

/**
 * One deck pin. The epoch is the row's presence epoch, so a pin is only live while the
 * same presence of that key is still in the deck; an item that leaves and returns gets a
 * new epoch and does not silently jump back to the top.
 */
interface DeckPin {
  key: string
  epoch: number
}

interface ReplacementNotice {
  from: string
  to: string
}

/** The deck's stored identity for one presence of a row. */
function pinOf(row: ItemRow): DeckPin {
  return { key: row.key, epoch: row.epoch }
}

/** Whether this row is the card currently under review. */
function isActiveRow(row: ItemRow, active: DeckPin | null): boolean {
  return active !== null && row.key === active.key && row.epoch === active.epoch
}

export function DeviationsPage(): JSX.Element {
  const { key } = useParams()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const view = searchParams.get('view') === 'history' ? 'history' : 'deck'
  const client = useQueryClient()
  const workflows = useWorkflows()
  // The Z02 tab is concrete; the registry only supplies labels and fields.
  const workflow = workflows.data?.find((item) => item.name === Z02_WORKFLOW) ?? workflows.data?.[0]
  const route = workflow?.route ?? null

  const [historyFilters, setHistoryFilters] =
    useState<HistoryFilters>(EMPTY_HISTORY_FILTERS)
  const [historyPage, setHistoryPage] = useState(1)
  const [historySize, setHistorySize] = useState(25)
  const [announcement, setAnnouncement] = useState('')
  const [actionError, setActionError] = useState<string | null>(null)
  const [replaying, setReplaying] = useState(false)
  const [active, setActive] = useState<DeckPin | null>(null)
  const [decided, setDecided] = useState<string | null>(null)
  const [replacement, setReplacement] = useState<ReplacementNotice | null>(null)
  // Pins are ephemeral and local to this page; they only reorder the deck.
  const [pins, setPins] = useState<DeckPin[]>([])

  const sync = useSync(workflow?.name ?? null)
  // One unfiltered page powers the deck and the tallies, like the legacy deck.
  const deck = useItems(route, {}, 500, view === 'deck')
  // History is the approved snapshot store, newest accept first, paginated by the server.
  const history = useHistory(
    route,
    historyFilters,
    historySize,
    view === 'history',
    (historyPage - 1) * historySize,
  )
  const currentDetail = useItem(route, view === 'deck' ? key ?? null : null)
  const historyDetail = useHistoryItem(route, view === 'history' ? key ?? null : null)
  const detail = view === 'history' ? historyDetail : currentDetail

  const allRows = useMemo(() => deck.data?.rows ?? [], [deck.data])
  // One list, one order. The card under review is pinned by identity, so an arriving
  // deviation can never take its place; `decided` hides a just-decided card for the
  // moment between the decision and the next poll, but never a failed accept that
  // returned for recovery.
  const rows = useMemo(
    () =>
      allRows.filter(
        (row) =>
          isDeckRow(row) &&
          (deckRowIdentity(row) !== decided || isReturnedRow(row)),
      ),
    [allRows, decided],
  )
  const orderedRows = useMemo(() => {
    const head = rows.find((row) => isActiveRow(row, active)) ?? rows[0]
    if (head === undefined) return []
    const others = rows.filter((row) => row !== head)
    const pinned = pins.flatMap((pin) =>
      others.filter((row) => row.key === pin.key && row.epoch === pin.epoch),
    )
    return [head, ...pinned, ...others.filter((row) => !pinned.includes(row))]
  }, [active, pins, rows])
  const tally = useMemo(
    () => ({
      accept: allRows.filter((row) => row.decision?.decision === 'accept').length,
      skip: allRows.filter((row) => row.decision?.decision === 'reject').length,
      pending: rows.length,
    }),
    [allRows, rows],
  )

  const activeRow = orderedRows[0]
  const cardDetail = useItem(route, view === 'deck' ? activeRow?.key ?? null : null)
  const activeDetail =
    activeRow !== undefined &&
    cardDetail.data !== undefined &&
    cardDetail.data.key === activeRow.key &&
    cardDetail.data.epoch === activeRow.epoch
      ? cardDetail.data
      : null
  // Adopt the head when nothing is under review, and warn when the reviewed card
  // disappears without the operator deciding it or picking another one.
  useEffect(() => {
    if (rows.some((row) => isActiveRow(row, active))) return
    const previous = allRows.find((row) => isActiveRow(row, active))
    const next = rows[0]
    // A retry hides the card while the extraction runs. Adopt the next card silently:
    // the retried card returns at the back of the deck, never hoisted to the head.
    if (previous?.activeJob?.kind === 'extract') {
      setActive(next === undefined ? null : pinOf(next))
      return
    }
    if (active !== null && next !== undefined) {
      const focused = document.activeElement
      if (
        focused instanceof HTMLElement &&
        focused.matches('input, textarea, select')
      ) {
        focused.blur()
      }
      setReplacement({ from: active.key, to: next.key })
      setAnnouncement(
        `Card changed from ${active.key} to ${next.key}. Review the new deviation before accepting.`,
      )
    }
    setActive(next === undefined ? null : pinOf(next))
  }, [active, allRows, rows])

  function showView(next: 'deck' | 'history'): void {
    navigate(next === 'history' ? '/deviations-z02?view=history' : '/deviations-z02')
  }

  const decide = useDecideDecision(route)
  const patch = usePatchFields(route)
  const undo = useUndoDecision(route)
  const submit = useSubmitJob(route)
  const retryExtraction = useRetryExtraction(route)

  /**
   * Replace the pin list with the picker's checked keys, in check order. Each pin stores
   * the row's current epoch so a later poll that removes and re-adds the key cannot make
   * an old pin live again (D-08). The first checked card becomes the one under review.
   */
  function handleSelection(keys: string[]): void {
    const next = keys.flatMap((key) =>
      rows.filter((row) => row.key === key).map(pinOf),
    )
    setPins(next)
    if (next[0] !== undefined) {
      setActive(next[0])
    }
    setReplacement(null)
  }

  /**
   * Accept is the deck's submission action (Option C): it stores the card's cleaned
   * values, records the decision, and enqueues the submit job when there is at least one
   * non-empty value. A card with no changes records the decision only. If the job cannot
   * be queued, the local accept is undone so the card stays actionable.
   *
   * Skip remains local: it records the decision and writes nothing to Salesforce.
   */
  async function handleDecide(
    row: ItemRow,
    decision: DecisionKind,
    values: Record<string, string | null>,
  ): Promise<boolean> {
    setActionError(null)
    try {
      const submitted = await acceptAndSubmit(decision, values, {
        patch: (changes) => patch.mutateAsync({ key: row.key, changes }),
        decide: (kind) => decide.mutateAsync({ key: row.key, decision: kind }),
        submit: () => submit.mutateAsync({ key: row.key }),
        undo: () => undo.mutateAsync({ key: row.key }),
      })
      setDecided(deckRowIdentity(row))
      const next = orderedRows[1]
      setActive(next === undefined ? null : pinOf(next))
      setReplacement(null)
      const left = Math.max(0, rows.length - 1)
      const action =
        decision === 'accept'
          ? submitted
            ? 'Accepted & queued for update'
            : 'Accepted'
          : 'Skipped'
      setAnnouncement(
        `${action} ${row.key}` +
          (left === 0 ? ' · deck complete' : ` · ${left} to review`),
      )
      return true
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'decision failed')
      return false
    }
  }

  /** The card asks for another extraction; the backend owns whether it is allowed. */
  function handleRetryExtraction(itemKey: string): void {
    setActionError(null)
    setReplacement(null)
    retryExtraction.mutate(
      { key: itemKey },
      {
        onSuccess: () => {
          // The retried card hides while the job runs and returns at the back of the FIFO
          // deck. Release its active/pin slot now so it cannot pop back in front later.
          setPins((current) => current.filter((pin) => pin.key !== itemKey))
          const next = orderedRows.find((row) => row.key !== itemKey)
          setActive(next === undefined ? null : pinOf(next))
          setAnnouncement(`Retrying extraction for ${itemKey}`)
        },
        onError: (error) => setActionError(error.message),
      },
    )
  }

  function handleUndo(itemKey: string): void {
    setActionError(null)
    undo.mutate(
      { key: itemKey },
      {
        onSuccess: () => {
          setDecided(null)
          setAnnouncement(`Restored ${itemKey}`)
        },
        onError: (error) => setActionError(error.message),
      },
    )
  }

  /** Undo every skipped decision and put those cards back in the deck. */
  async function replaySkipped(): Promise<void> {
    if (route === null) return
    const skipped = allRows.filter(
      (row) =>
        row.decision?.decision === 'reject' &&
        DECIDABLE_STATUSES.has(row.status),
    )
    if (skipped.length === 0) return
    setReplaying(true)
    setActionError(null)
    try {
      await Promise.all(skipped.map((row) => api.undoDecision(route, row.key)))
      setDecided(null)
      setAnnouncement(`Restored ${skipped.length} skipped to the deck`)
      await client.invalidateQueries({ queryKey: ['items', route] })
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'replay failed')
    } finally {
      setReplaying(false)
    }
  }

  if (workflows.isLoading) return <Spinner />
  if (!workflow) return <Text>The Deviations Z02 workflow is not registered.</Text>

  return (
    <FlexLayout direction="column" gap={2}>
      <FlexLayout justify="space-between" align="center" gap={2} wrap>
        <H1>{workflow.label}</H1>
        <FlexLayout gap={2} align="center" wrap>
          <Text color="secondary">
            {sync.data ? `${sync.data.rowsRead} rows in the last refresh` : 'no refresh yet'}
          </Text>
          <ToggleButtonGroup
            aria-label="View"
            value={view}
            onChange={(event) => {
              const next = event.currentTarget.value
              if (next === 'deck' || next === 'history') showView(next)
            }}
          >
            <ToggleButton value="deck">Deck</ToggleButton>
            <ToggleButton value="history">History</ToggleButton>
          </ToggleButtonGroup>
        </FlexLayout>
      </FlexLayout>

      {view === 'deck' ? (
        <DecisionDeck
          rows={orderedRows}
          pickerRows={rows}
          selection={pins.map((pin) => pin.key)}
          onSelection={handleSelection}
          fields={workflow.fields}
          terminalLabels={workflow.terminalLabels}
          detail={activeDetail}
          tally={tally}
          error={actionError ?? (deck.error ? deck.error.message : null)}
          announcement={announcement}
          listUrl={workflow.listUrl ?? ''}
          onDecide={handleDecide}
          onReplay={() => void replaySkipped()}
          replaying={replaying}
          onRetryExtraction={handleRetryExtraction}
          retrying={retryExtraction.isPending}
          replacement={replacement}
          onClearReplacement={() => setReplacement(null)}
          onHistory={() => showView('history')}
          onRefresh={() => void deck.refetch()}
          refreshing={deck.isFetching}
        />
      ) : (
        <HistoryTable
          rows={history.data?.rows ?? []}
          fields={workflow.fields}
          terminalLabels={workflow.terminalLabels}
          listUrl={workflow.listUrl ?? ''}
          filters={historyFilters}
          onFilters={(next) => {
            setHistoryFilters(next)
            setHistoryPage(1)
          }}
          page={historyPage}
          size={historySize}
          total={history.data?.total ?? 0}
          onPage={setHistoryPage}
          onSize={(next) => {
            setHistorySize(next)
            setHistoryPage(1)
          }}
          loading={history.isLoading}
          onOpen={(itemKey) =>
            navigate(
              `/deviations-z02/${encodeURIComponent(itemKey)}?view=history`,
            )
          }
        />
      )}

      {key ? (
        detail.data ? (
          <ItemDrawer
            detail={detail.data}
            fields={workflow.fields}
            refKinds={workflow.refKinds}
            terminalLabels={workflow.terminalLabels}
            onClose={() => showView(view)}
            onUndoDecision={
              view === 'deck' ? () => handleUndo(detail.data.key) : undefined
            }
            undoing={undo.isPending}
          />
        ) : detail.error ? (
          <Banner status="error">
            <BannerContent>{detail.error.message}</BannerContent>
          </Banner>
        ) : (
          <Spinner />
        )
      ) : null}
    </FlexLayout>
  )
}

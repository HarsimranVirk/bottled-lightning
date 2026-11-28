/**
 * The review deck, kept in the legacy deck's shape: one card, tallies, the same four
 * editable parameters and full-width Skip/Accept buttons. Accept now also queues the
 * update when the card has changed values; Skip remains local. Cards leave with the
 * legacy slide animation after the server confirms.
 *
 */

import type { JSX } from 'react'
import {
  Button,
  Card,
  CardContent,
  Dialog,
  DialogCloseButton,
  DialogContent,
  DialogHeader,
  FlexLayout,
  GridLayout,
  Spinner,
  StackLayout,
  StatusIndicator,
  Text,
} from '@salt-ds/core'
import { DoubleChevronLeftIcon, RefreshIcon, SuccessIcon } from '@salt-ds/icons'
import { useEffect, useState } from 'react'

import type { DecisionKind, ItemDetail, ItemRow, WorkflowFieldView } from '../api'
import { changesFor, draftFor } from '../format'
import { deckRowIdentity } from '../deck'
import { DecisionCard } from './DecisionCard'
import { DeckPicker } from './DeckPicker'

export interface DeckTally {
  accept: number
  skip: number
  pending: number
}

interface Props {
  /** The card order: pinned rows first, then the natural deck order. */
  rows: ItemRow[]
  /** Natural deck order for the picker's options, so its list stays stable. */
  pickerRows: ItemRow[]
  /** Keys pinned by the operator, in check order. */
  selection: string[]
  /** Report a new checked-key list to the page that owns the pins. */
  onSelection: (keys: string[]) => void
  fields: WorkflowFieldView[]
  terminalLabels: Record<string, string>
  detail: ItemDetail | null
  tally: DeckTally
  error: string | null
  announcement: string
  listUrl: string
  onDecide: (
    row: ItemRow,
    decision: DecisionKind,
    values: Record<string, string | null>,
  ) => Promise<boolean>
  onReplay: () => void
  replaying: boolean
  /** Queue one more extraction for the top card's item. */
  onRetryExtraction: (key: string) => void
  /** A retry request is in flight. */
  retrying: boolean
  /** An automatic replacement awaiting confirmation on Accept. */
  replacement: { from: string; to: string } | null
  /** Clear the replacement warning after review or a deliberate decision. */
  onClearReplacement: () => void
  onHistory: () => void
  onRefresh: () => void
  refreshing: boolean
}

export function DecisionDeck({
  rows,
  pickerRows,
  selection,
  onSelection,
  fields,
  terminalLabels,
  detail,
  tally,
  error,
  announcement,
  listUrl,
  onDecide,
  onReplay,
  replaying,
  onHistory,
  onRefresh,
  refreshing,
  onRetryExtraction,
  retrying,
  replacement,
  onClearReplacement,
}: Props): JSX.Element {
  const [pending, setPending] = useState<DecisionKind | null>(null)
  const [leaving, setLeaving] = useState<{
    row: ItemRow
    decision: DecisionKind
    detail: ItemDetail | null
    values: Record<string, string>
  } | null>(null)
  const [draft, setDraft] = useState<{
    identity: string
    values: Record<string, string>
  } | null>(null)
  const [confirmationOpen, setConfirmationOpen] = useState(false)
  const active = rows[0]
  const activeIdentity = active === undefined ? null : deckRowIdentity(active)
  const initial = active === undefined
    ? {}
    : Object.fromEntries(fields.map((field) => [field.key, draftFor(field, active)]))
  const activeValues =
    activeIdentity !== null && draft?.identity === activeIdentity ? draft.values : initial
  const top = leaving?.row ?? active
  const values = leaving?.values ?? activeValues
  const matchingDetail =
    active !== undefined &&
    detail !== null &&
    detail.key === active.key &&
    detail.epoch === active.epoch
      ? detail
      : null
  const cardDetail = leaving?.detail ?? matchingDetail
  const upcoming = leaving === null ? rows[1] : active
  const busy = pending !== null || leaving !== null || confirmationOpen
  const canAct = active !== undefined && !busy && !retrying

  useEffect(() => {
    setDraft((current) =>
      current !== null && current.identity !== activeIdentity ? null : current,
    )
  }, [activeIdentity])

  async function performDecision(
    decision: DecisionKind,
    row: ItemRow,
    rowValues: Record<string, string>,
    rowDetail: ItemDetail | null,
  ): Promise<void> {
    setPending(decision)
    const changes = decision === 'accept' ? changesFor(fields, rowValues) : {}
    const ok = await onDecide(row, decision, changes)
    setPending(null)
    if (!ok) return
    const focused = document.activeElement
    if (
      focused instanceof HTMLElement &&
      focused.matches('input, textarea, select')
    ) {
      focused.blur()
    }
    setLeaving({ row, decision, detail: rowDetail, values: rowValues })
    window.setTimeout(() => setLeaving(null), 420)
  }

  async function decide(decision: DecisionKind): Promise<void> {
    if (active === undefined || !canAct) return
    if (decision === 'accept' && replacement !== null) {
      setConfirmationOpen(true)
      return
    }
    await performDecision(decision, active, activeValues, matchingDetail)
  }

  function reviewAgain(): void {
    setConfirmationOpen(false)
    setDraft(null)
    onClearReplacement()
  }

  function proceedWithAccept(): void {
    if (active === undefined) return
    setConfirmationOpen(false)
    onClearReplacement()
    void performDecision('accept', active, activeValues, matchingDetail)
  }


  const leavingClass =
    leaving === null ? null : leaving.decision === 'accept' ? 'deck-out-right' : 'deck-out-left'

  return (
    <StackLayout gap={1}>
      <FlexLayout justify="space-between" align="center" gap={2} wrap className="deck-bar">
        <FlexLayout gap={2} align="center" wrap>
          <FlexLayout gap={1} align="center">
            <StatusIndicator status="success" />
            <Text>{tally.accept} accepted</Text>
          </FlexLayout>
          <FlexLayout gap={1} align="center">
            <StatusIndicator status="error" />
            <Text>{tally.skip} skipped</Text>
          </FlexLayout>
          <FlexLayout gap={1} align="center">
            <StatusIndicator status="info" />
            <Text>{tally.pending} to review</Text>
          </FlexLayout>
        </FlexLayout>
        <Button appearance="bordered" onClick={onRefresh} disabled={refreshing}>
          <RefreshIcon aria-hidden /> Reload deck
        </Button>
      </FlexLayout>

      <Text aria-live="polite" color="secondary" styleAs="label" className="deck-bar">
        {announcement}
      </Text>

      {error ? (
        <FlexLayout gap={1} align="center">
          <StatusIndicator status="error" />
          <Text color="error">{error}</Text>
        </FlexLayout>
      ) : null}

      {pickerRows.length > 0 ? (
        <DeckPicker
          rows={pickerRows}
          selected={selection}
          onSelected={onSelection}
        />
      ) : null}

      {top === undefined ? (
        <Card elevation="raised" accent="top">
          <CardContent>
            <StackLayout gap={1} className="deck-complete">
              <Text styleAs="h3">Deck complete 🎉</Text>
              <Text color="secondary">
                {tally.accept} accepted · {tally.skip} skipped. Accepted items with changed
                values are queued for update and verified in the background; Implement
                remains disabled until the final phase.
              </Text>
              <FlexLayout gap={2} justify="center" className="deck-complete-actions">
                {tally.skip > 0 ? (
                  <Button appearance="bordered" onClick={onReplay} disabled={replaying}>
                    {replaying ? <Spinner size="small" /> : null}
                    Replay skipped ({tally.skip})
                  </Button>
                ) : null}
                <Button appearance="bordered" onClick={onHistory}>
                  View history
                </Button>
                <Button appearance="bordered" onClick={onRefresh} disabled={refreshing}>
                  <RefreshIcon aria-hidden /> Reload deck
                </Button>
              </FlexLayout>
            </StackLayout>
          </CardContent>
        </Card>
      ) : (
        <>
          <div
            className={`deck-card-wrap deck-card ${leavingClass ?? ''}${
              replacement?.to === active?.key ? ' deck-card-highlight' : ''
            }`}
          >
            <DecisionCard
              key={deckRowIdentity(top)}
              row={top}
              fields={fields}
              terminalLabels={terminalLabels}
              detail={cardDetail}
              values={values}
              listUrl={listUrl}
              onField={(key, value) => {
                if (active === undefined) return
                setDraft({
                  identity: deckRowIdentity(active),
                  values: { ...activeValues, [key]: value },
                })
              }}
              onRetryExtraction={() => onRetryExtraction(top.key)}
              retrying={retrying}
              disabled={!canAct}
            />
          </div>

          <GridLayout columns={2} gap={1} className="deck-bar">
            <Button
              appearance="solid"
              disabled={!canAct}
              onClick={() => void decide('reject')}
              style={{ width: '100%', minHeight: 40 }}
            >
              <DoubleChevronLeftIcon aria-hidden /> Skip
            </Button>
            <Button
              sentiment="accented"
              appearance="solid"
              disabled={!canAct}
              onClick={() => void decide('accept')}
              style={{ width: '100%', minHeight: 40 }}
            >
              <SuccessIcon aria-hidden /> Accept &amp; update
            </Button>
          </GridLayout>

          {upcoming ? (
            <Text color="secondary" styleAs="label">
              next up: {upcoming.key}
            </Text>
          ) : null}
        </>
      )}

      <Dialog
        open={confirmationOpen}
        onOpenChange={(open) => {
          if (!open) reviewAgain()
        }}
        size="small"
      >
        <DialogHeader
          header="Deviation card changed"
          actions={<DialogCloseButton onClick={reviewAgain} />}
        />
        <DialogContent>
          <StackLayout gap={2}>
            <Text>
              The active deviation changed from {replacement?.from ?? '—'} to{' '}
              {replacement?.to ?? '—'}. Review the current card before accepting.
            </Text>
            <FlexLayout gap={1} justify="end">
              <Button appearance="bordered" onClick={reviewAgain}>
                Review Again
              </Button>
              <Button appearance="solid" onClick={proceedWithAccept}>
                Proceed
              </Button>
            </FlexLayout>
          </StackLayout>
        </DialogContent>
      </Dialog>
    </StackLayout>
  )
}

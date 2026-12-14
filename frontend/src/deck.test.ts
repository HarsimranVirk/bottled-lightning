/** Deck membership: present, decidable, and the failed-accepted exception. */

import { describe, expect, it } from 'vitest'

import type { DecisionView, ItemRow } from './api'
import { deckRowIdentity, isDeckRow, isReturnedRow } from './deck'
function row(overrides: Partial<ItemRow> = {}): ItemRow {
  return {
    epoch: 1,
    fields: {},
    key: 'Deviation-03112026-486382',
    present: true,
    status: 'ready',
    ...overrides,
  }
}

function decision(value: string): DecisionView {
  return { at: '2026-11-05T09:00:00Z', decision: value }
}

describe('isDeckRow', () => {
  it('shows a present, undecided, decidable item', () => {
    expect(isDeckRow(row())).toBe(true)
  })

  it('never shows an item that left the Salesforce list', () => {
    expect(isDeckRow(row({ present: false }))).toBe(false)
    expect(isDeckRow(row({ present: false, status: 'needs_review' }))).toBe(false)
  })

  it('shows a failed accepted item again for recovery', () => {
    expect(
      isDeckRow(
        row({ status: 'needs_review', decision: decision('accept') }),
      ),
    ).toBe(true)
  })

  it('keeps decided items out otherwise', () => {
    expect(isDeckRow(row({ decision: decision('accept') }))).toBe(false)
    expect(isDeckRow(row({ decision: decision('reject') }))).toBe(false)
  })

  it('hides in-flight and terminal statuses', () => {
    for (const status of ['submitting', 'applying', 'completed', 'closed']) {
      expect(isDeckRow(row({ status }))).toBe(false)
    }
  })

  it('hides a retry extraction as soon as its job is active', () => {
    expect(
      isDeckRow(
        row({
          status: 'needs_review',
          activeJob: {
            id: 8,
            workflow: 'deviations_z02',
            item: 'Deviation-03112026-486382',
            kind: 'extract',
            status: 'queued',
            attempts: 0,
            createdAt: '2026-11-05T09:00:00Z',
          },
        }),
      ),
    ).toBe(false)
  })

  it('recognises only an accepted item in needs_review as returned', () => {
    expect(
      isReturnedRow(row({ status: 'needs_review', decision: decision('accept') })),
    ).toBe(true)
    expect(isReturnedRow(row({ status: 'needs_review' }))).toBe(false)
    expect(isReturnedRow(row({ status: 'ready', decision: decision('accept') }))).toBe(false)
  })
})

describe('deckRowIdentity', () => {
  it('treats one presence of a key as the same card and a reappearance as different', () => {
    expect(deckRowIdentity(row())).toBe(deckRowIdentity(row()))
    expect(deckRowIdentity(row())).not.toBe(deckRowIdentity(row({ epoch: 2 })))
  })
})

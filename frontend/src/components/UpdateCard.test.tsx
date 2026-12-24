/** Home update card: availability, queued/installing states, picker and retry. */

import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { Release, UpdateStatus } from '../api'
import { UpdateCard } from './UpdateCard'

const AVAILABLE: UpdateStatus = {
  status: 'update-available',
  updateAvailable: true,
  detail: 'ok',
  error: null,
  latest: 'v0.4.0',
  downloadUrl: 'https://github.com/o/r/x.whl',
}

const FAILED: UpdateStatus = {
  status: 'failed',
  updateAvailable: false,
  detail: 'URLError: offline',
  error: 'offline',
  latest: null,
  downloadUrl: null,
}

const WAITING: UpdateStatus = {
  status: 'waiting',
  updateAvailable: true,
  detail: 'jobs are running',
  error: null,
  latest: 'v0.4.0',
  downloadUrl: null,
}

const RELEASES: Release[] = [
  { tag: 'v0.4.0', publishedAt: '2026-11-14T00:00:00Z', installed: false },
  { tag: 'v0.3.0', publishedAt: '2026-10-01T00:00:00Z', installed: true },
]

function renderCard(overrides: Partial<Parameters<typeof UpdateCard>[0]> = {}) {
  return render(
    <UpdateCard
      version="0.3.0"
      update={AVAILABLE}
      releases={[]}
      installing={false}
      busy={false}
      checking={false}
      onInstall={vi.fn()}
      onInstallRelease={vi.fn()}
      onCheck={vi.fn()}
      {...overrides}
    />,
  )
}

describe('UpdateCard', () => {
  it('installs when the app is idle', async () => {
    const user = userEvent.setup()
    const onInstall = vi.fn()
    renderCard({ onInstall })

    expect(screen.getByText('Version 0.3.0')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Install update' }))
    expect(onInstall).toHaveBeenCalledTimes(1)
  })

  it('keeps the action usable while jobs run and says it will wait', async () => {
    const user = userEvent.setup()
    const onInstall = vi.fn()
    renderCard({ busy: true, onInstall })

    expect(screen.getByText(/after all jobs complete/i)).toBeInTheDocument()
    const button = screen.getByRole('button', { name: 'Install update' })
    expect(button).toBeEnabled()
    await user.click(button)
    expect(onInstall).toHaveBeenCalledTimes(1)
  })

  it('shows the queued state with the guard reason', () => {
    renderCard({ update: WAITING })
    expect(screen.getByText(/waiting to install v0\.4\.0 — jobs are running/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Install update' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Install release' })).toBeNull()
  })

  it('shows the restarting state', () => {
    renderCard({ update: { ...AVAILABLE, status: 'installing' }, installing: true })
    expect(screen.getByText(/the app will restart/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Install update' })).toBeNull()
  })

  it('shows a failed check', () => {
    renderCard({ update: FAILED })
    expect(screen.getByText(/Update check failed: offline/)).toBeInTheDocument()
  })

  it('forces a retry after a failed check', async () => {
    const user = userEvent.setup()
    const onCheck = vi.fn()
    renderCard({ update: FAILED, onCheck })

    await user.click(screen.getByRole('button', { name: 'Check for updates' }))
    expect(onCheck).toHaveBeenCalledTimes(1)
  })

  it('disables the check while it runs', () => {
    renderCard({ update: FAILED, checking: true })
    expect(screen.getByRole('button', { name: /checking/i })).toBeDisabled()
  })

  it('offers a check when the last check succeeded', async () => {
    const user = userEvent.setup()
    const onCheck = vi.fn()
    renderCard({
      update: { ...AVAILABLE, status: 'up-to-date', updateAvailable: false },
      onCheck,
    })
    expect(screen.getByText('Up to date.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Check for updates' }))
    expect(onCheck).toHaveBeenCalledTimes(1)
  })

  it('installs the newest release from the picker by default', async () => {
    const user = userEvent.setup()
    const onInstallRelease = vi.fn()
    renderCard({ releases: RELEASES, onInstallRelease })

    await user.click(screen.getByRole('button', { name: 'Install release' }))
    expect(onInstallRelease).toHaveBeenCalledWith('v0.4.0')
  })

  it('marks the running release in the picker', async () => {
    const user = userEvent.setup()
    renderCard({ releases: RELEASES })

    await user.click(screen.getByRole('combobox', { name: 'Release' }))
    expect(await screen.findByRole('option', { name: 'v0.3.0 (installed)' })).toBeInTheDocument()
  })
})

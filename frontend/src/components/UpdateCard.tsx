/** Home card: the running version, update availability, install action and release picker. */

import { useState } from 'react'
import type { JSX } from 'react'
import {
  Button,
  Card,
  Dropdown,
  FlexLayout,
  FormField,
  FormFieldLabel,
  H3,
  Option,
  Spinner,
  Text,
} from '@salt-ds/core'

import type { Release, UpdateStatus } from '../api'

interface Props {
  version: string
  update: UpdateStatus | undefined
  /** Newest five releases from GitHub, or `undefined` while the list loads. */
  releases: Release[] | undefined
  /** A install request is in flight (the mutation, not the server-side install). */
  installing: boolean
  /** Jobs are queued or running; installing is still allowed, it just waits for them. */
  busy: boolean
  checking: boolean
  error?: string | null
  /** Install the newest release (the "Update available" button). */
  onInstall: () => void
  /** Install a specific release chosen in the picker, e.g. `v0.5.6` (rollback). */
  onInstallRelease: (tag: string) => void
  onCheck: () => void
}

/**
 * The home update card.
 *
 * Installing is always clickable: when jobs are running the server answers `waiting` and
 * installs once the queue drains, so the card tells the user that instead of disabling the
 * button. A separate "Install a specific release" section offers the newest five releases,
 * the running one marked, so a bad release can be rolled back by choosing an older one.
 */
export function UpdateCard({
  version,
  update,
  releases,
  installing,
  busy,
  checking,
  error = null,
  onInstall,
  onInstallRelease,
  onCheck,
}: Props): JSX.Element {
  const installingNow = installing || update?.status === 'installing'
  const waitingNow = update?.status === 'waiting'
  const available = update?.updateAvailable === true
  const failed = update?.status === 'failed'
  const tags = releases ?? []
  const [choice, setChoice] = useState<string | null>(null)
  const selected = choice ?? tags[0]?.tag ?? null

  return (
    <Card>
      <FlexLayout direction="column" gap={1}>
        <H3>Version {version}</H3>
        {installingNow ? (
          <FlexLayout gap={1} align="center">
            <Spinner size="small" />
            <Text>
              Installing {update?.latest ?? 'the update'}… the app will restart.
            </Text>
          </FlexLayout>
        ) : waitingNow ? (
          <FlexLayout gap={1} align="center">
            <Spinner size="small" />
            <Text>
              Waiting to install {update?.latest ?? 'the update'} —{' '}
              {update?.detail ?? 'the app is busy'}. It installs and restarts by itself once the
              way is clear.
            </Text>
          </FlexLayout>
        ) : available ? (
          <FlexLayout gap={1} align="center" wrap>
            <Text>Update {update?.latest ?? ''} is available.</Text>
            <Button appearance="bordered" onClick={onInstall}>
              Install update
            </Button>
            {busy ? (
              <Text color="secondary">
                Jobs are running — the update will be installed after all jobs complete.
              </Text>
            ) : null}
          </FlexLayout>
        ) : failed ? (
          <Text color="secondary">
            Update check failed: {update?.error ?? 'unknown error'}
          </Text>
        ) : (
          <Text color="secondary">Up to date.</Text>
        )}
        {installingNow || waitingNow ? null : (
          <FlexLayout gap={1} align="center" wrap>
            <Button appearance="bordered" onClick={onCheck} disabled={checking}>
              {checking ? 'Checking…' : 'Check for updates'}
            </Button>
          </FlexLayout>
        )}
        {installingNow || waitingNow || tags.length === 0 ? null : (
          <FlexLayout direction="column" gap={1}>
            <Text color="secondary">Install a specific release</Text>
            <FlexLayout gap={1} align="center" wrap>
              <FormField labelPlacement="left" className="update-release">
                <FormFieldLabel>Release</FormFieldLabel>
                <Dropdown
                  bordered
                  value={selected ?? ''}
                  selected={selected === null ? [] : [selected]}
                  onSelectionChange={(_event, next) => setChoice(next[0] ?? null)}
                >
                  {tags.map((release) => (
                    <Option key={release.tag} value={release.tag}>
                      {release.installed ? `${release.tag} (installed)` : release.tag}
                    </Option>
                  ))}
                </Dropdown>
              </FormField>
              <Button
                appearance="bordered"
                disabled={selected === null}
                onClick={() => {
                  if (selected !== null) onInstallRelease(selected)
                }}
              >
                Install release
              </Button>
              {busy ? (
                <Text color="secondary">
                  Jobs are running — the release will be installed after all jobs complete.
                </Text>
              ) : null}
            </FlexLayout>
          </FlexLayout>
        )}
        {error ? <Text color="secondary">{error}</Text> : null}
      </FlexLayout>
    </Card>
  )
}

import { describe, expect, it } from 'vitest'
import {
  applicationIndicator,
  buildIndicator,
  certificateIndicator,
  containerIndicator,
  containerReason,
  domainIndicator,
  domainReason,
  eventIndicator,
  infraIndicator,
  issuedCertificateIndicator,
  migrationIndicator,
  pathIndicator,
  settingIndicator,
  stackServiceIndicator,
  taskIndicator,
  tunnelIndicator,
  workerIndicator,
  workerReason,
} from '@/lib/indicators'
import type { ApplicationSummary, ContainerView, DomainView, WorkerView } from '@/services/api'

describe('indicators', () => {
  it.each([
    ['not_configured', { state: 'idle', label: 'Not configured' }],
    ['applying', { state: 'busy', label: 'Applying' }],
    ['ok', { state: 'ok', label: 'OK' }],
    ['retrying', { state: 'warning', label: 'Retrying' }],
    ['error', { state: 'error', label: 'Error' }],
  ] as const)('settingIndicator: %s', (state, indicator) => {
    expect(settingIndicator(state)).toEqual(indicator)
  })

  it.each([
    [false, false, null, 'busy', 'waiting'],
    [false, true, null, 'busy', 'waiting'],
    [true, false, null, 'busy', 'syncing'],
    [true, true, null, 'ok', 'ready'],
    [false, false, 'CA unavailable', 'error', 'update failed'],
    [true, false, 'copy failed', 'error', 'update failed'],
    [true, true, 'renewal rejected', 'warning', 'ready'],
  ] as const)(
    'certificateIndicator: coverage %s, applied %s, error %s',
    (covered, synced, error, state, label) => {
      expect(certificateIndicator({ covered, synced, error, expiry: null })).toEqual({
        state,
        label,
      })
    }
  )

  it.each([
    ['healthy', 'ok', 'tunnel healthy'],
    ['degraded', 'warning', 'tunnel degraded'],
    ['down', 'error', 'tunnel down'],
    ['inactive', 'idle', 'tunnel inactive'],
  ] as const)('tunnelIndicator: %s is %s', (status, state, label) => {
    expect(tunnelIndicator(status)).toEqual({ state, label })
  })

  it.each([
    [{ reason: null, error: null }, ''],
    [
      { reason: 'route', error: 'exit code 1' },
      'It could not be set up on its worker: exit code 1',
    ],
    [{ reason: 'dns', error: null }, 'Its DNS could not be updated.'],
    [{ reason: 'drifted', error: null }, 'It is being brought back in line with its settings.'],
    [{ reason: 'worker_not_ready', error: null }, 'Its worker is not ready.'],
    [{ reason: 'something_new', error: null }, 'something_new'],
  ])('domainReason: %o reads %s', (fields, text) => {
    const view = { status: 'pending', conforms: null, ...fields } as DomainView
    expect(domainReason(view)).toBe(text)
  })

  it.each([
    [{ reason: null, detail: null }, ''],
    [{ reason: 'ssh_unreachable', detail: null }, "Sage can't reach it to manage it."],
    [
      { reason: 'stack_down', detail: 'vector, telegraf' },
      'Part of what runs your applications there is down: vector, telegraf',
    ],
    [{ reason: 'renamed', detail: 'w2' }, 'Its machine has another name in Tailscale now: w2'],
    [{ reason: 'replaced', detail: null }, 'Another machine has its name in Tailscale now.'],
    [{ reason: 'other_worker', detail: 'w1' }, 'Its machine is set up as another worker: w1'],
    [{ reason: 'traefik_down', detail: 'ignored' }, "It isn't serving its names."],
    [{ reason: 'something_new', detail: null }, 'something_new'],
  ])('workerReason: %o reads %s', (fields, text) => {
    const view = { status: 'not ready', ready: false, ...fields } as WorkerView
    expect(workerReason(view)).toBe(text)
  })

  it.each([
    [{ reason: null, detail: null }, ''],
    [{ reason: 'unhealthy', detail: null }, 'Its health check is failing.'],
    [{ reason: 'failed', detail: 'pull timed out' }, 'It failed: pull timed out'],
    [{ reason: 'failed', detail: null }, 'It failed.'],
    [
      { reason: 'restore_incomplete', detail: 'disk full' },
      'A volume restore may be incomplete: disk full',
    ],
    [{ reason: 'unreachable', detail: 'ignored' }, "Its worker can't be reached."],
    [{ reason: 'something_new', detail: null }, 'something_new'],
  ])('containerReason: %o reads %s', (fields, text) => {
    const view = { headline: 'error', config: 'current', ...fields } as ContainerView
    expect(containerReason(view)).toBe(text)
  })

  it.each([
    ['active', 'ok'],
    ['error', 'error'],
    ['deploying', 'busy'],
    ['starting', 'busy'],
    ['stopping', 'busy'],
    ['backup', 'busy'],
    ['restoring', 'busy'],
    ['recovering', 'busy'],
    ['checking', 'busy'],
    ['inactive', 'idle'],
  ] as const)('containerIndicator: %s is %s', (headline, state) => {
    expect(containerIndicator(headline)).toEqual({ state, label: headline })
  })

  it.each([
    ['error', 'failed', 'error', 'failed'],
    ['error', 'restore_incomplete', 'error', 'restore incomplete'],
    ['error', 'unexpected_running', 'error', 'running when stopped'],
    ['recovering', 'interrupted', 'busy', 'recovering'],
    ['recovering', 'backup_interrupted', 'busy', 'resuming'],
    ['error', 'something_new', 'error', 'error'],
  ] as const)('containerIndicator: %s for %s reads %s %s', (headline, reason, state, label) => {
    expect(containerIndicator(headline, reason)).toEqual({ state, label })
  })

  it.each([
    [0, 0, 'idle', 'No containers'],
    [2, 2, 'ok', '2 of 2 active'],
    [1, 2, 'warning', '1 of 2 active'],
    [0, 2, 'idle', '0 of 2 active'],
  ] as const)(
    'applicationIndicator: %s of %s containers active is %s',
    (active_count, container_count, state, label) => {
      const application = { active_count, container_count } as ApplicationSummary
      expect(applicationIndicator(application)).toEqual({ state, label })
    }
  )

  it.each([
    ['online', 'ok'],
    ['not ready', 'warning'],
    ['offline', 'error'],
    ['checking', 'busy'],
    ['adding', 'busy'],
    ['repairing', 'busy'],
    ['rebooting', 'busy'],
    ['removing', 'busy'],
  ] as const)('workerIndicator: %s is %s', (status, state) => {
    expect(workerIndicator(status)).toEqual({ state, label: status })
  })

  it.each([
    ['offline', 'ssh_unreachable', 'error', 'SSH down'],
    ['not ready', 'tailnet_unreachable', 'warning', 'tunnel only'],
    ['not ready', 'other_worker', 'warning', 'another worker'],
    ['broken', 'renamed', 'error', 'broken'],
    ['checking', 'manager_offline', 'busy', 'manager offline'],
    ['not ready', 'something_new', 'warning', 'not ready'],
  ] as const)('workerIndicator: %s for %s reads %s %s', (status, reason, state, label) => {
    expect(workerIndicator(status, reason)).toEqual({ state, label })
  })

  it.each([
    ['direct', 'ok'],
    ['relay', 'warning'],
    ['relay blr', 'warning'],
  ])('pathIndicator: %s is %s', (path, state) => {
    expect(pathIndicator(path)).toEqual({ state, label: path })
  })

  it.each([
    ['running', 'ok'],
    ['restarting', 'warning'],
    ['paused', 'warning'],
    ['exited', 'error'],
    ['missing', 'error'],
  ] as const)('infraIndicator: a stack container that is %s is %s', (status, state) => {
    expect(infraIndicator({ name: 'traefik', status })).toEqual({
      state,
      label: `traefik: ${status}`,
    })
  })

  it.each([
    ['pending', 'idle', 'pending'],
    ['syncing', 'busy', 'syncing'],
    ['synced', 'ok', 'synced'],
    ['error', 'error', 'sync failed'],
  ] as const)('domainIndicator: %s is %s', (status, state, label) => {
    expect(domainIndicator(status)).toEqual({ state, label })
  })

  it.each([
    ['queued', 'idle', 'Queued'],
    ['running', 'busy', 'Building'],
    ['cancelling', 'busy', 'Cancelling'],
    ['succeeded', 'ok', 'Built'],
    ['failed', 'error', 'Failed'],
    ['cancelled', 'idle', 'Cancelled'],
    ['interrupted', 'warning', 'Interrupted'],
  ] as const)('buildIndicator: %s is %s', (status, state, label) => {
    expect(buildIndicator(status)).toEqual({ state, label })
  })

  it.each([
    ['completed', 'ok'],
    ['failed', 'error'],
    ['cancelled', 'warning'],
    ['interrupted', 'warning'],
    ['running', 'busy'],
    ['queued', 'idle'],
    ['anything else', 'idle'],
  ])('taskIndicator: %s is %s', (status, state) => {
    expect(taskIndicator(status)).toEqual({ state, label: status })
  })

  it.each([
    ['admitted', { state: 'busy', label: 'admitted' }],
    ['succeeded', { state: 'ok', label: 'succeeded' }],
    ['interrupted', { state: 'warning', label: 'interrupted' }],
    ['rejected', { state: 'error', label: 'rejected' }],
    ['recovery_failed', { state: 'error', label: 'recovery failed' }],
    ['observed', undefined],
  ] as const)('eventIndicator: %s', (transition, expected) => {
    expect(eventIndicator(transition)).toEqual(expected)
  })

  it('migrationIndicator says whether a run was applied, refused or not finished', () => {
    expect(migrationIndicator('applied')).toEqual({ state: 'ok', label: 'applied' })
    expect(migrationIndicator('refused')).toEqual({ state: 'error', label: 'refused' })
    expect(migrationIndicator('unfinished')).toEqual({ state: 'warning', label: 'not finished' })
  })

  it.each([
    ['running', null, { state: 'ok', label: 'running' }],
    ['running', 'healthy', { state: 'ok', label: 'running · healthy' }],
    ['running', 'degraded', { state: 'warning', label: 'running · degraded' }],
    ['running', 'down', { state: 'error', label: 'running · down' }],
    ['running', 'inactive', { state: 'idle', label: 'running · inactive' }],
    ['restarting', 'healthy', { state: 'warning', label: 'restarting · healthy' }],
    ['exited', 'degraded', { state: 'error', label: 'exited · degraded' }],
  ] as const)('stackServiceIndicator: %s + %s', (status, tunnel, expected) => {
    expect(stackServiceIndicator({ name: 'cloudflared', status }, tunnel)).toEqual(expected)
  })

  it.each([
    [[], false, { state: 'idle', label: 'retiring' }],
    [[], true, { state: 'idle', label: 'retiring' }],
    [['a.example.test'], true, { state: 'ok', label: 'ready' }],
    [['a.example.test'], false, { state: 'warning', label: 'not ready' }],
  ] as const)('issuedCertificateIndicator: names %j, valid %s', (names, valid, expected) => {
    expect(
      issuedCertificateIndicator({
        id: 'manager',
        names: [...names],
        valid,
        expiry: null,
        error: null,
      })
    ).toEqual(expected)
  })
})

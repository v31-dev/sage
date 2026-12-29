import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import { formatDate } from '@/lib/utils'
import WorkerStackCard from '@/pages/Worker/WorkerStackCard.vue'
import type { AppInfo, Worker, WorkerCertificate } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { readyCertificate, worker as listed } from '../helpers/workers'

const worker = (subdomain: string | null, overrides: Partial<Worker> = {}): Worker => ({
  ...listed('w1', 'online', { subdomain }),
  containers: [],
  removal_refusal: null,
  platform_backup: null,
  kept_folders: [],
  registry: null,
  ...overrides,
})

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('the stack', () => {
  function mountStack(
    tunnelStatus: string | null,
    tunnel: Worker['tunnel'] = null,
    knowledge: Worker['report']['knowledge'] = 'known'
  ) {
    const store = useAppStore()
    store.info = {
      settings: {
        cloudflare: { details: { tunnel_name: 'sage-example.test', tunnel_status: tunnelStatus } },
      },
    } as unknown as AppInfo
    const current = worker('eu1', {
      tunnel,
      tunnel_name: 'sage-example.test-w1',
      report: {
        knowledge,
        traefik_reachable: knowledge === 'unobserved' ? null : true,
        stack_down: knowledge === 'unobserved' ? [] : ['cloudflared-discovery'],
        stack:
          knowledge === 'unobserved'
            ? []
            : [
                ['traefik', 'running'],
                ['vector', 'running'],
                ['cloudflared', 'running'],
                ['cloudflared-discovery', 'restarting'],
              ],
        containers: knowledge === 'unobserved' ? null : 0,
      },
    })
    return mount(WorkerStackCard, {
      props: { worker: current },
      global: { stubs: { CopyButton: true } },
    })
  }

  function stack(...args: Parameters<typeof mountStack>) {
    const wrapper = mountStack(...args)
    return Object.fromEntries(
      wrapper.findAll('[data-stack]').map(tile => [
        tile.get('[data-stack-name]').text(),
        {
          states: tile.findAll('[data-slot=badge]').map(badge => badge.text()),
          tunnel: tile.find('[data-tunnel-detail]').exists()
            ? tile.get('[data-tunnel-detail]').text().trim()
            : undefined,
        },
      ])
    )
  }

  it('gives each container its reported state', () => {
    expect(stack(null).traefik).toEqual({ states: ['running'], tunnel: undefined })
    expect(stack(null).vector).toEqual({ states: ['running'], tunnel: undefined })
  })

  it('folds tunnel status into the tile header and keeps only the tunnel name in the copy bar', () => {
    const shown = stack('degraded', 'down')
    expect(shown.cloudflared).toEqual({
      states: ['running · down'],
      tunnel: 'sage-example.test-w1',
    })
    expect(shown['cloudflared-discovery']).toEqual({
      states: ['restarting · degraded'],
      tunnel: 'sage-example.test',
    })
    expect(stack(null).cloudflared).toEqual({
      states: ['running'],
      tunnel: 'sage-example.test-w1',
    })
  })

  it('keeps every container with its last seen state alongside live tunnel status while the report is not current', () => {
    const shown = stack('healthy', 'healthy', 'stale')
    expect(Object.keys(shown)).toEqual([
      'traefik',
      'vector',
      'cloudflared',
      'cloudflared-discovery',
    ])
    expect(shown.traefik).toEqual({ states: ['last seen running'], tunnel: undefined })
    expect(shown['cloudflared-discovery']).toEqual({
      states: ['last seen restarting', 'healthy'],
      tunnel: 'sage-example.test',
    })
  })

  it('says the worker has not reported yet before its first report', () => {
    const wrapper = mountStack(null, null, 'unobserved')
    expect(wrapper.findAll('[data-stack]')).toHaveLength(0)
    expect(wrapper.text()).toContain('Not reported yet.')
  })
})

const ownExpiry = '2027-02-02T00:00:00+00:00'
const discoveryExpiry = '2027-03-03T00:00:00+00:00'
const ready = (expiry: string): WorkerCertificate => ({
  covered: true,
  synced: true,
  expiry,
  error: null,
})

function certificates(
  own: WorkerCertificate,
  discovery: WorkerCertificate,
  report: Worker['report'] = worker('eu1').report
) {
  const current = worker('eu1', { certificates: { worker: own, discovery }, report })
  const wrapper = mount(WorkerStackCard, {
    props: { worker: current },
  })
  return { wrapper, field: (role: string) => wrapper.get(`[data-certificate="${role}"]`) }
}

describe('certificates', () => {
  it('shows separate applied expiries even without a current stack report', () => {
    useAppStore().info = {
      settings: {
        cloudflare: {
          details: {
            certificates: [
              { id: 'worker:w1', expiry: '2050-01-01T00:00:00+00:00' },
              { id: 'discovery', expiry: '2051-01-01T00:00:00+00:00' },
            ],
          },
        },
      },
    } as unknown as AppInfo
    const { wrapper, field } = certificates(ready(ownExpiry), ready(discoveryExpiry), {
      ...worker('eu1').report,
      knowledge: 'stale',
    })
    expect(field('worker').text()).toContain(`Valid until ${formatDate(ownExpiry)}`)
    expect(field('worker').text()).not.toContain(formatDate(discoveryExpiry))
    expect(field('discovery').text()).toContain(`Valid until ${formatDate(discoveryExpiry)}`)
    expect(field('discovery').text()).not.toContain(formatDate(ownExpiry))
    expect(wrapper.text()).not.toContain('2050')
    expect(wrapper.text()).not.toContain('2051')
  })

  it.each(['worker', 'discovery'])(
    'keeps %s errors and stale expiry out of the other certificate',
    role => {
      const failed = { covered: false, synced: true, expiry: ownExpiry, error: 'CA unavailable' }
      const { field } = certificates(
        role === 'worker' ? failed : ready(ownExpiry),
        role === 'discovery' ? failed : ready(discoveryExpiry)
      )
      const other = role === 'worker' ? 'discovery' : 'worker'
      expect(field(role).text()).toContain('update failed')
      expect(field(role).text()).toContain('CA unavailable')
      expect(field(role).text()).not.toContain('Valid until')
      expect(field(other).text()).toContain('ready')
      expect(field(other).text()).not.toContain('CA unavailable')
    }
  )

  it.each(['worker', 'discovery'])(
    'shows a still-valid %s certificate alongside its failed update',
    role => {
      const failed = { ...ready(ownExpiry), error: 'renewal rejected' }
      const { field } = certificates(
        role === 'worker' ? failed : readyCertificate,
        role === 'discovery' ? failed : readyCertificate
      )
      expect(field(role).text()).toContain('ready')
      expect(field(role).text()).toContain('renewal rejected')
      expect(field(role).text()).toContain(`Valid until ${formatDate(ownExpiry)}`)
    }
  )

  it('shows pending and syncing without an expiry until each applied state arrives', async () => {
    const { wrapper, field } = certificates(
      { covered: true, synced: false, expiry: ownExpiry, error: null },
      { covered: false, synced: false, expiry: discoveryExpiry, error: null }
    )
    expect(field('worker').text()).toContain('syncing')
    expect(field('discovery').text()).toContain('waiting')
    expect(wrapper.text()).not.toContain('Valid until')
    await wrapper.setProps({
      worker: worker('eu1', {
        certificates: { worker: ready(ownExpiry), discovery: ready(discoveryExpiry) },
      }),
    })
    expect(field('worker').text()).toContain(`Valid until ${formatDate(ownExpiry)}`)
    expect(field('discovery').text()).toContain(`Valid until ${formatDate(discoveryExpiry)}`)
  })
})

describe('the platform backup', () => {
  const taken_at = '2026-01-02T03:04:05'
  const shown = (platform_backup: Worker['platform_backup'], overrides: Partial<Worker> = {}) =>
    mount(WorkerStackCard, { props: { worker: worker('eu1', { platform_backup, ...overrides }) } })
      .get('[data-platform-backup]')
      .text()

  it('says whether the copy on the worker is up to date, and of when it is', () => {
    expect(shown(null)).toContain('not checked yet')
    const current = shown({ taken_at, error: null })
    expect(current).toContain(formatDate(taken_at))
    expect(current).toContain('up to date')
    expect(current).not.toContain('not up to date')
  })

  it('says why it could not be written, with the one that is there', () => {
    const failed = shown({ taken_at, error: 'No space left on device' })
    expect(failed).toContain('not up to date')
    expect(failed).toContain('No space left on device')
    expect(failed).toContain(formatDate(taken_at))
    expect(shown({ taken_at: null, error: 'No space left on device' })).toContain('None known')
  })

  it('does not call the copy of a worker out of contact up to date', () => {
    const gone = shown({ taken_at, error: null }, { ssh: 'unreachable' })
    expect(gone).toContain('last seen')
    expect(gone).not.toContain('up to date')
  })
})

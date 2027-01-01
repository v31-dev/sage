import { flushPromises, mount } from '@vue/test-utils'
import ResourceEventsButton from '@/components/ResourceEventsButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WorkerHeader from '@/pages/Worker/WorkerHeader.vue'
import {
  fetchWorkerEvents,
  rebootWorker,
  repairWorker,
  resyncWorker,
  type Worker,
  type WorkerMinute,
} from '@/services/api'
import { container } from '../helpers/containers'
import { worker as listed } from '../helpers/workers'

vi.mock('vue-router', async () => {
  const actual = await vi.importActual<typeof import('vue-router')>('vue-router')
  return { ...actual, useRouter: () => ({ push: vi.fn() }) }
})
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  rebootWorker: vi.fn(async () => ({ task_id: 't1' })),
  repairWorker: vi.fn(async () => ({ task_id: 't1' })),
  resyncWorker: vi.fn(async () => ({ task_id: 't1' })),
  fetchWorkerEvents: vi.fn(async () => []),
}))

const worker = (subdomain: string | null, overrides: Partial<Worker> = {}): Worker => ({
  ...listed('w1', 'online', { subdomain }),
  containers: [],
  removal_refusal: null,
  platform_backup: null,
  kept_folders: [],
  registry: null,
  ...overrides,
})

const linkStub = { props: ['to'], template: '<a :href="to"><slot /></a>' }

function shown(current: Worker, label: string) {
  const wrapper = mount(WorkerHeader, {
    props: { worker: current, loadWorkerStatus: async () => {} },
    global: {
      stubs: {
        EditWorkerButton: true,
        ConfirmationButton: true,
        StateIndicator: true,
        ResourceEventsButton: true,
        CopyButton: true,
        RouterLink: linkStub,
      },
    },
  })
  const field = wrapper.findAll('label').find(found => found.text() === label)!
  return field.element.nextElementSibling!.textContent!.trim()
}

// The shared events button is generic, so its props are read by their shape.
type EventsProps = {
  title: string
  topic: string
  scope: string
  load: (afterId?: number) => Promise<unknown>
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('the subdomain', () => {
  it('is that of the worker it is given', () => {
    expect(shown(worker('eu1'), 'Subdomain')).toBe('eu1')
  })

  it('is a dash for a worker that has none yet', () => {
    expect(shown(worker(null), 'Subdomain')).toBe('-')
  })
})

describe('application memory', () => {
  const memory = (current: Worker) =>
    mount(WorkerHeader, {
      props: { worker: current, loadWorkerStatus: async () => {} },
      global: {
        stubs: {
          EditWorkerButton: true,
          ConfirmationButton: true,
          CopyButton: true,
          ResourceEventsButton: true,
          RouterLink: linkStub,
        },
      },
    })
      .get('[data-application-memory]')
      .text()

  it("shows what the applications may use and the host and Sage's reserve", () => {
    const text = memory(
      worker('eu1', { memory: { total_mb: 956, reserved_mb: 512, applications_mb: 444 } })
    )
    expect(text).toContain('0.4 GB')
    expect(text).toContain('0.5 GB kept for the host and Sage')
  })

  it('shows a dash before the worker has reported its memory', () => {
    expect(memory(worker('eu1'))).toBe('Application Memory-')
  })
})

describe('live metrics', () => {
  const minute: WorkerMinute = {
    ts: '2026-10-29T12:00:00+00:00',
    cpu_pct: 42.5,
    mem_used_mb: 2048,
    mem_cached_mb: 256,
    disk_used_gb: 30,
    load_avg_1m: 0.5,
    load_avg_5m: 0.4,
    load_avg_15m: 0.3,
    net_rx_kbps: 1500,
    net_tx_kbps: 250,
    cpu_cores: 4,
    mem_total_mb: 8192,
    disk_total_gb: 100,
  }

  it('shows live CPU, memory, disk, and network from worker.metrics', () => {
    const text = mount(WorkerHeader, {
      props: { worker: worker('eu1', { metrics: minute }), loadWorkerStatus: async () => {} },
      global: {
        stubs: {
          EditWorkerButton: true,
          ConfirmationButton: true,
          CopyButton: true,
          ResourceEventsButton: true,
          RouterLink: linkStub,
        },
      },
    })
      .get('[data-live-metrics]')
      .text()

    expect(text).toContain('4 cores')
    expect(text).toContain('2 / 8 GB')
    expect(text).toContain('30 / 100 GB')
    expect(text).toContain('1.5 Mbps')
    expect(text).toContain('0.3 Mbps')
  })
})

describe('the worker', () => {
  const confirmation = {
    props: ['triggerText', 'onConfirm', 'disabled', 'disabledReason', 'body'],
    template:
      '<button :data-action="triggerText" :disabled="disabled" :data-reason="disabled ? disabledReason : undefined" :data-body="body" @click="onConfirm()">{{ triggerText }}</button>',
  }

  function mountHeader(current: Worker) {
    const loadWorkerStatus = vi.fn(async () => {})
    const wrapper = mount(WorkerHeader, {
      props: { worker: current, loadWorkerStatus },
      global: {
        stubs: {
          EditWorkerButton: true,
          ConfirmationButton: confirmation,
          ResourceEventsButton: true,
          RouterLink: linkStub,
        },
      },
    })
    return { wrapper, loadWorkerStatus }
  }

  it('distinguishes a restart request from an unknown check and a clear result', async () => {
    const { wrapper } = mountHeader(worker('eu1', { restart_required: true }))
    expect(wrapper.text()).toContain('Restart this worker to finish applying system updates.')
    await wrapper.setProps({ worker: worker('eu1', { restart_required: null }) })
    expect(wrapper.text()).toContain('Sage can’t tell whether system updates need a restart.')
    await wrapper.setProps({ worker: worker('eu1', { restart_required: false }) })
    expect(wrapper.text()).not.toContain('system updates')
  })

  it('keeps the restart impact current while the dialog is open', async () => {
    const web = container({
      view: { headline: 'error', reason: 'unhealthy', detail: null, config: 'current' },
    })
    web.domains.push({
      id: 'd1',
      type: 'tcp',
      name: 'db',
      port: 5432,
      service: null,
      pool: null,
      cors_origins: null,
      host: 'db.eu1.int.example.com',
      address: 'db.eu1.int.example.com:8443',
      worker: 'w1',
      container: { id: web.id, worker: 'w1', application: web.application },
      callers: [],
      view: { status: 'synced', conforms: true, reason: null, error: null },
      created_at: web.created_at,
      updated_at: web.updated_at,
    })
    const jobs = container({
      id: 'c2',
      application: { ...web.application, name: 'jobs', label: 'Jobs' },
    })
    jobs.runtime.reading!.state = 'exited'
    const current = worker('eu1', { builds: true, containers: [web, jobs] })
    const wrapper = mount(WorkerHeader, {
      props: { worker: current, loadWorkerStatus: async () => {} },
      global: { stubs: { ResourceEventsButton: true, RouterLink: linkStub } },
    })
    try {
      await wrapper
        .findAll('button')
        .find(b => b.text() === 'Restart')!
        .trigger('click')
      await flushPromises()
      const dialog = () => document.querySelector('[role="dialog"]')!.textContent
      expect(dialog()).toContain('Demo / Web')
      expect(dialog()).toContain('db.eu1.int.example.com:8443')
      expect(dialog()).toContain('image registry')
      expect(dialog()).not.toContain('Jobs')
      await wrapper.setProps({
        worker: worker('eu1', {
          containers: [{ ...jobs, runtime: { ...jobs.runtime, knowledge: 'stale' } }],
        }),
      })
      expect(dialog()).toContain('Demo / Jobs')
      expect(dialog()).toContain('status unknown')
      expect(dialog()).not.toContain('db.eu1')
      expect(dialog()).not.toContain('image registry')
      await wrapper.setProps({ worker: worker('eu1') })
      expect(dialog()).toContain('No application containers')
      await wrapper.setProps({ worker: worker('eu2', { hostname: 'w2' }) })
      await flushPromises()
      expect(document.querySelector('[role="dialog"]')).toBeNull()
    } finally {
      wrapper.unmount()
    }
  })

  it('disables Delete while the manager would refuse it, and says why', () => {
    const { wrapper } = mountHeader(
      worker('eu1', { removal_refusal: "A worker with containers can't be removed." })
    )

    expect(wrapper.get('[data-action="Delete"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-action="Delete"]').attributes('data-reason')).toBe(
      "A worker with containers can't be removed."
    )
    expect(wrapper.get('[data-removal-refusal]').text()).toBe(
      "A worker with containers can't be removed."
    )
  })

  it('says that data kept there goes too, unless there is known to be none', () => {
    const body = (kept_folders: Worker['kept_folders']) =>
      mountHeader(worker('eu1', { kept_folders }))
        .wrapper.get('[data-action="Delete"]')
        .attributes('data-body')
    const kept = {
      container_id: 'c1',
      path: '/opt/sage/containers/c1',
      application: 'demo-web',
      deleting: false,
    }
    expect(body([])).not.toContain('data kept there')
    expect(body([kept])).toContain('data kept there')
    expect(body(null)).toContain('data kept there')
  })

  it('leaves Delete enabled, with no refusal shown, for a worker the manager would remove', () => {
    const { wrapper } = mountHeader(worker('eu1'))

    expect(wrapper.get('[data-action="Delete"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-removal-refusal]').exists()).toBe(false)
  })

  it('shows Edit and Delete as icons in the header, and Resync, Repair, Restart, Event Logs, and a Metrics link in the footer', () => {
    const mountFooter = (current: Worker) =>
      mount(WorkerHeader, {
        props: { worker: current, loadWorkerStatus: async () => {} },
        global: {
          stubs: {
            ResourceEventsButton: { template: '<button>Event Logs</button>' },
            RouterLink: linkStub,
          },
        },
      })
    const actions = (current: Worker, slot: string) =>
      mountFooter(current)
        .get(`[data-slot=${slot}]`)
        .findAll('button')
        .map(button => [button.text(), button.attributes('aria-label'), button.element.disabled])
    const removing = worker('eu1', {
      view: { status: 'removing', reason: null, detail: null, ready: false },
    })

    expect(actions(worker('eu1'), 'card-action')).toEqual([
      ['', 'Edit', false],
      ['', 'Delete', false],
    ])
    expect(actions(removing, 'card-action')).toEqual([
      ['', 'Edit', true],
      ['', 'Delete', true],
    ])
    expect(actions(worker('eu1'), 'card-footer')).toEqual([
      ['Resync', undefined, false],
      ['Repair', undefined, true],
      ['Restart', undefined, false],
      ['Event Logs', undefined, false],
    ])
    expect(actions(removing, 'card-footer')).toEqual([
      ['Resync', undefined, true],
      ['Repair', undefined, true],
      ['Restart', undefined, true],
      ['Event Logs', undefined, false],
    ])

    const metricsLink = mountFooter(worker('eu1')).get('[data-slot=card-footer] a')
    expect(metricsLink.text()).toBe('Metrics')
    expect(metricsLink.attributes('href')).toBe('/workers/w1/metrics')
  })

  it.each([
    ['online', {}, '', '', ''],
    ['not ready', {}, '', '', ''],
    ['not ready', { ssh: 'unreachable' as const }, '', "This worker can't be reached.", ''],
    [
      'offline',
      { ssh: 'unreachable' as const },
      '',
      'This worker is offline.',
      'This worker is offline.',
    ],
    [
      'broken',
      { ssh: 'unreachable' as const },
      '',
      'This worker is broken.',
      'This worker is broken.',
    ],
    [
      'checking',
      { ssh: 'unobserved' as const },
      '',
      'This worker is being checked.',
      'This worker is being checked.',
    ],
    ['checking', {}, '', '', 'This worker is being checked.'],
    ['rebooting', {}, '', '', 'This worker is restarting.'],
    [
      'adding',
      {},
      'This worker is being added.',
      'This worker is being added.',
      'This worker is being added.',
    ],
    [
      'repairing',
      {},
      'This worker is being repaired.',
      'This worker is being repaired.',
      'This worker is being repaired.',
    ],
    [
      'removing',
      {},
      'This worker is being removed.',
      'This worker is being removed.',
      'This worker is being removed.',
    ],
  ] as const)(
    '%s, says why Delete, Resync and Restart are disabled',
    (status, overrides, del, resync, restart) => {
      const { wrapper } = mountHeader(
        worker('eu1', { view: { status, reason: null, detail: null, ready: false }, ...overrides })
      )
      const reason = (action: string) => {
        const button = wrapper.get(`[data-action="${action}"]`)
        expect(button.attributes('disabled') !== undefined).toBe(!!button.attributes('data-reason'))
        return button.attributes('data-reason') ?? ''
      }

      expect([reason('Delete'), reason('Resync'), reason('Restart')]).toEqual([
        del,
        resync,
        restart,
      ])
    }
  )

  it.each([
    ['offline', 'ssh_unreachable'],
    ['broken', 'replaced'],
  ] as const)('says that an %s worker is removed from Sage only', (status, reason) => {
    const { wrapper } = mountHeader(
      worker('eu1', { view: { status, reason, detail: null, ready: false } })
    )

    expect(wrapper.get('[data-action="Delete"]').attributes('data-body')).toContain(
      'it is removed from Sage only, and its VM has to be cleaned up by hand'
    )
  })

  it.each(['owned_elsewhere', 'other_worker'])(
    "says that a worker whose machine isn't its own is removed from Sage only: %s",
    reason => {
      const view = { status: 'not ready' as const, reason, detail: null, ready: false }
      const { wrapper } = mountHeader(worker('eu1', { view }))
      expect(wrapper.get('[data-action="Delete"]').attributes('data-body')).toContain(
        'Sage leaves it alone: it is removed from Sage only'
      )
    }
  )

  it('labels its state by why it is not online, and says why in the tooltip', () => {
    const { wrapper } = mountHeader(
      worker('eu1', {
        view: { status: 'offline', reason: 'ssh_unreachable', detail: null, ready: false },
      })
    )
    const badge = wrapper
      .findAllComponents(StateIndicator)
      .find(indicator => indicator.props('tooltip'))!

    expect(badge.text()).toBe('SSH down')
    expect(badge.props('tooltip')).toBe("Sage can't reach it to manage it.")
  })

  it('shows its tailnet address', () => {
    expect(shown(worker('eu1', { address: '100.64.0.9' }), 'IP')).toBe('100.64.0.9')
  })

  it.each([
    ['Resync', resyncWorker],
    ['Restart', rebootWorker],
  ] as const)('%s asks for it, then loads the worker again', async (action, call) => {
    const { wrapper, loadWorkerStatus } = mountHeader(worker('eu1'))

    await wrapper.get(`[data-action="${action}"]`).trigger('click')
    await flushPromises()

    expect(call).toHaveBeenCalledWith('w1')
    expect(loadWorkerStatus).toHaveBeenCalledOnce()
  })

  const broken = (reason: string, overrides: Partial<Worker> = {}) =>
    worker('eu1', { view: { status: 'broken', reason, detail: null, ready: false }, ...overrides })

  it('repairs a worker whose name another machine has', async () => {
    const { wrapper, loadWorkerStatus } = mountHeader(broken('replaced'))
    await wrapper.get('[data-action="Repair"]').trigger('click')
    await flushPromises()

    expect(repairWorker).toHaveBeenCalledWith('w1')
    expect(loadWorkerStatus).toHaveBeenCalledOnce()
  })

  it.each([
    [worker('eu1'), "This worker doesn't need a repair."],
    [broken('renamed'), 'Give a machine the name w1 in Tailscale first.'],
    [broken('replaced'), undefined],
  ])('says why Repair is disabled (%#)', (current, reason) => {
    const button = mountHeader(current).wrapper.get('[data-action="Repair"]')
    expect(button.attributes('data-reason') || undefined).toBe(reason)
    expect(button.attributes('disabled') !== undefined).toBe(!!reason)
  })

  it('warns of a Deploy that waits only when there is one', () => {
    const body = (current: Worker) =>
      mountHeader(current).wrapper.get('[data-action="Repair"]').attributes('data-body')
    const waiting = container({ queued: [{ operation: 'deploy', task_id: 't1', after: null }] })
    expect(body(broken('replaced', { containers: [container()] }))).not.toContain('Deploy still')
    expect(body(broken('replaced', { containers: [waiting] }))).toContain('A Deploy still waiting')
  })

  it('shows the Builds badge only on workers enabled for builds', () => {
    expect(
      mountHeader(worker('eu1', { builds: false }))
        .wrapper.find('[data-builds-badge]')
        .exists()
    ).toBe(false)
    expect(
      mountHeader(worker('eu1', { builds: true }))
        .wrapper.get('[data-builds-badge]')
        .text()
    ).toBe('Builds')
  })
})

describe('the event logs of the worker', () => {
  it('are titled by its hostname and follow and load its own events', async () => {
    const events = mount(WorkerHeader, {
      props: { worker: worker('eu1'), loadWorkerStatus: async () => {} },
      global: { stubs: { ResourceEventsButton: true, RouterLink: linkStub } },
    })
      .findComponent(ResourceEventsButton)
      .props() as EventsProps

    expect([events.title, events.topic, events.scope]).toEqual([
      'Event Logs · w1',
      'worker-events:w1',
      'worker:w1',
    ])
    await events.load(7)
    expect(fetchWorkerEvents).toHaveBeenCalledWith('w1', 7)
  })
})

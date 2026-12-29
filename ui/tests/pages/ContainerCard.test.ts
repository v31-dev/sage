import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ContainerCard from '@/pages/Application/ContainerCard.vue'
import CopyButton from '@/components/CopyButton.vue'
import DomainCard from '@/components/DomainCard.vue'
import DomainDialog from '@/components/DomainDialog.vue'
import ResourceEventsButton from '@/components/ResourceEventsButton.vue'
import {
  acknowledgeRestore,
  fetchContainerEvents,
  type Application,
  type Container,
  type Domain,
  type DomainStatus,
  type WorkerStatus,
} from '@/services/api'
import { container } from '../helpers/containers'
import { worker } from '../helpers/workers'
import { useAppStore } from '@/stores/app'

vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchContainerEvents: vi.fn(async () => []),
  acknowledgeRestore: vi.fn(async () => ({ task_id: 't1' })),
}))

const listed = (hostname: string, status: WorkerStatus) => worker(hostname, status)

const application = {
  name: 'web',
  label: 'Web',
  project: { name: 'demo', label: 'Demo' },
}

// A domain, with its state's `status` and `error` given apart.
const domain = ({
  status = 'synced',
  error = null,
  ...overrides
}: Partial<Domain> & { status?: DomainStatus; error?: string | null } = {}) =>
  ({
    id: 'd1',
    name: 'shop',
    type: 'public',
    port: 80,
    service: null,
    pool: null,
    cors_origins: null,
    host: 'shop.example.test',
    address: 'https://shop.example.test',
    worker: 'w1',
    container: { id: 'c1', worker: 'w1', application },
    callers: [],
    view: {
      status,
      conforms: status === 'synced',
      reason: status === 'error' ? 'dns' : null,
      error,
    },
    ...overrides,
  }) as Domain

function mountCard(hostname = 'w1', domains: Domain[] = []) {
  return mount(ContainerCard, {
    props: {
      application: {} as Application,
      container: container({ worker: { hostname, subdomain: 'red' }, domains }),
      loadApplication: async () => {},
    },
    global: {
      stubs: {
        DeleteContainerButton: true,
        DeployApplicationButton: true,
        StopApplicationButton: true,
        ResourceEventsButton: true,
        DomainDialog: true,
        ConfirmationButton: true,
        CopyButton: true,
        RouterLink: RouterLinkStub,
      },
    },
  })
}

// The Worker row's value: the worker's link and its status.
const workerRow = (wrapper: ReturnType<typeof mountCard>) =>
  wrapper.get('[data-worker]').element.parentElement!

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

it('shows its ID', () => {
  expect(mountCard().get('[data-id]').text()).toBe('c1')
})

describe('an incomplete restore', () => {
  it('binds the confirmation to one incident and follows changes to its eligibility', async () => {
    const loadApplication = vi.fn(async () => {})
    const affected = container({
      view: { headline: 'error', reason: 'restore_incomplete', detail: null, config: 'current' },
      restore_incident: 'r1',
    })
    const wrapper = mount(ContainerCard, {
      props: { application: application as Application, container: affected, loadApplication },
      attachTo: document.body,
      global: {
        stubs: {
          ContainerMenu: true,
          DeleteContainerButton: true,
          DeployApplicationButton: true,
          StopApplicationButton: true,
          ResourceEventsButton: true,
          DomainDialog: true,
          RouterLink: RouterLinkStub,
        },
      },
    })
    const dialog = () => document.body.querySelector('[role=dialog]')
    const confirm = () =>
      [...dialog()!.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Acknowledge')!
    const open = async () => {
      await wrapper.get('[role=alert] button').trigger('click')
      await flushPromises()
    }
    try {
      await open()
      expect(dialog()!.textContent).toContain('Web on w1')
      expect(dialog()!.textContent).toContain('scheduled')
      expect(dialog()!.textContent).toContain('does not repair')
      const stop = { operation: 'stop' as const, task_id: 't0', after: null }
      await wrapper.setProps({ container: { ...affected, queued: [stop] } as Container })
      expect(confirm().disabled).toBe(false)
      await wrapper.setProps({ container: { ...affected, live: 'delete' } as Container })
      expect(confirm().disabled).toBe(true)
      expect(dialog()!.textContent).toContain('This container is being deleted.')
      await wrapper.setProps({ container: affected })
      expect(confirm().disabled).toBe(false)
      await wrapper.setProps({ container: { ...affected, restore_incident: 'r2' } })
      await flushPromises()
      expect(dialog()).toBeNull()
      expect(acknowledgeRestore).not.toHaveBeenCalled()
      await open()
      confirm().click()
      await flushPromises()
      expect(acknowledgeRestore).toHaveBeenCalledWith('demo', 'web', 'c1', 'r2')
      expect(loadApplication).toHaveBeenCalledOnce()
      await wrapper.setProps({ container: container() })
      expect(wrapper.find('[role=alert]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })
})

describe('the worker of the container', () => {
  it('links to the worker’s page', () => {
    expect(mountCard('w1').getComponent<typeof RouterLinkStub>('[data-worker]').props('to')).toBe(
      '/workers/w1'
    )
  })

  it.each([
    'online',
    'not ready',
    'offline',
    'checking',
    'rebooting',
    'adding',
    'removing',
  ] as WorkerStatus[])('says %s as the status the list has for the worker', status => {
    useAppStore().workers = [listed('w1', status), listed('w2', 'online')]

    expect(workerRow(mountCard('w1')).textContent).toBe(`w1 ${status}`.replace(/\s+/g, ' '))
  })

  it('shows no status before the list of workers has loaded or for a worker that is not in it', () => {
    const store = useAppStore()
    expect(workerRow(mountCard()).textContent!.trim()).toBe('w1')

    store.workers = [listed('w2', 'online')]
    expect(workerRow(mountCard('w1')).textContent!.trim()).toBe('w1')
  })

  it('follows the list when the manager pushes another', async () => {
    const store = useAppStore()
    store.workers = [listed('w1', 'online')]
    const wrapper = mountCard()
    expect(workerRow(wrapper).textContent).toContain('online')

    store.workers = [listed('w1', 'rebooting')]
    await flushPromises()

    expect(workerRow(wrapper).textContent).toContain('rebooting')
  })
})

describe('the domains of the container', () => {
  it('has a Domains heading whose Add is for this container, with no domains yet', () => {
    const wrapper = mountCard('w1')
    const domains = wrapper.get('[data-domains]')

    expect(domains.text()).toContain('Domains')
    expect(domains.getComponent(DomainDialog).props()).toMatchObject({
      container: { id: 'c1', worker: 'w1' },
      domain: undefined,
    })
    expect(wrapper.find('[data-domain]').exists()).toBe(false)
  })

  it('shows a card for each domain, on its container', () => {
    const wrapper = mountCard('w1', [
      domain(),
      domain({ id: 'd2', address: 'https://other.example.test' }),
    ])

    expect(wrapper.findAll('[data-address]').map(link => link.attributes('href'))).toEqual([
      'https://shop.example.test',
      'https://other.example.test',
    ])
    expect(wrapper.findAllComponents(DomainCard).map(card => card.props('inContainer'))).toEqual([
      true,
      true,
    ])
  })

  it('shows the public names first, then the internal and TCP ones', () => {
    const wrapper = mountCard('w1', [
      domain({ id: 'd1', type: 'internal', host: 'api.red.int.example.test' }),
      domain({ id: 'd2', host: 'b.example.test' }),
      domain({ id: 'd3', type: 'tcp', host: 'db.red.int.example.test' }),
      domain({ id: 'd4', host: 'c.example.test' }),
    ])

    expect(wrapper.findAll('[data-host]').map(host => host.text())).toEqual([
      'b.example.test',
      'c.example.test',
      'api.red.int.example.test',
      'db.red.int.example.test',
    ])
  })

  it('follows the container’s domain updates', async () => {
    const wrapper = mountCard('w1', [domain()])

    await wrapper.setProps({
      container: {
        ...wrapper.props('container'),
        domains: [domain({ id: 'd2', address: 'https://new.example.test', status: 'syncing' })],
      },
    })

    expect(wrapper.findAll('[data-address]').map(link => link.attributes('href'))).toEqual([
      'https://new.example.test',
    ])
    expect(wrapper.get('[data-domain]').text()).toContain('syncing')
  })

  it("shows the card's Delete as an icon, with the menu of more actions right of it", () => {
    const wrapper = mount(ContainerCard, {
      props: {
        application: {} as Application,
        container: container({ worker: { hostname: 'w1', subdomain: 'red' } }),
        loadApplication: async () => {},
      },
      global: {
        stubs: {
          DeployApplicationButton: true,
          StopApplicationButton: true,
          ResourceEventsButton: true,
          DomainDialog: true,
          RouterLink: RouterLinkStub,
        },
      },
    })

    expect(
      wrapper
        .get('[data-slot=card-action]')
        .findAll('button')
        .map(button => [button.text(), button.attributes('aria-label')])
    ).toEqual([
      ['', 'Delete'],
      ['', 'More actions'],
    ])
  })

  it('links to the address, copies it, and shows its type, service and pool', () => {
    const wrapper = mountCard('w1', [domain({ service: 'shop', pool: 'eu' })])
    const card = wrapper.get('[data-domain]')

    expect(card.get('[data-address]').attributes('href')).toBe('https://shop.example.test')
    expect(card.getComponent(CopyButton).props('text')).toBe('https://shop.example.test')
    expect(card.text()).toContain('synced')
    expect(card.text()).toContain('Public')
    expect(card.get('[data-service]').text()).toBe('shop')
    expect(card.get('[data-pool]').text()).toBe('eu')
  })

  it('shows a TCP address without an HTTP link', () => {
    const wrapper = mountCard('w1', [
      domain({
        type: 'tcp',
        host: 'db.red.int.example.test',
        address: 'db.red.int.example.test:8443',
      }),
    ])
    const card = wrapper.get('[data-domain]')

    expect(card.get('[data-address]').element.tagName).toBe('SPAN')
    expect(card.text()).toContain('db.red.int.example.test:8443')
    expect(card.text()).toContain('TCP')
  })

  it.each([
    ['pending', 'pending'],
    ['syncing', 'syncing'],
    ['synced', 'synced'],
    ['error', 'sync failed'],
  ] as const)(
    'shows the record sync state %s separately from container health',
    (status, label) => {
      const wrapper = mountCard('w1', [
        domain({ status, error: status === 'error' ? 'DNS: unavailable' : null }),
      ])

      expect(wrapper.text()).toContain('active')
      expect(wrapper.get('[data-domain]').text()).toContain(label)
      if (status === 'error')
        expect(wrapper.get('[data-domain] [data-reason]').text()).toBe(
          'Its DNS could not be updated: DNS: unavailable'
        )
    }
  )

  it.each([
    [{ covered: false, synced: false, expiry: null, error: null }, 'waiting'],
    [{ covered: true, synced: false, expiry: null, error: null }, 'syncing'],
    [{ covered: true, synced: true, expiry: null, error: null }, 'ready'],
  ])('shows an internal name’s worker certificate: %j', (certificate, shown) => {
    useAppStore().workers = [
      worker('w1', 'online', { certificates: { worker: certificate, discovery: certificate } }),
    ]
    const internal = domain({ type: 'internal', address: 'https://shop.red.int.example.test' })

    expect(mountCard('w1', [internal]).get('[data-certificate]').text()).toBe(shown)
    expect(mountCard('w1', [domain()]).find('[data-certificate]').exists()).toBe(false)
  })
})

describe('the deployed build of a Git container', () => {
  const gitApplication = {
    ...application,
    type: 'git',
    image: null,
    repo: 'https://github.com/user/web.git',
  } as Application

  const mountGitCard = (build: NonNullable<ReturnType<typeof container>['build']>) =>
    mount(ContainerCard, {
      props: {
        application: gitApplication,
        container: container({
          worker: { hostname: 'w1', subdomain: 'red' },
          build,
        }),
        loadApplication: async () => {},
      },
      global: {
        stubs: {
          ContainerStatus: true,
          DeleteContainerButton: true,
          ContainerMenu: true,
          DeployApplicationButton: true,
          StopApplicationButton: true,
          ResourceEventsButton: true,
          DomainDialog: true,
          CopyButton: true,
          RouterLink: RouterLinkStub,
        },
      },
    })

  it('leads with the commit linked to the application builds page and an external commit link', () => {
    const sha = 'a'.repeat(40)
    const wrapper = mountGitCard({
      task_id: 'b9',
      ref: 'main',
      sha,
      commit_url: `https://github.com/user/web/commit/${sha}`,
      finished_at: '2026-12-13T10:01:00Z',
      exists: true,
    })

    const buildLink = wrapper.getComponent<typeof RouterLinkStub>('[data-deployed-build]')
    expect(buildLink.props('to')).toEqual({
      path: '/applications/demo/web/builds',
      query: { build: 'b9' },
    })
    expect(buildLink.text()).toBe(`main · ${sha.slice(0, 7)}`)
    const commit = wrapper.get('[data-deployed-commit]')
    expect(commit.attributes('href')).toBe(`https://github.com/user/web/commit/${sha}`)
  })

  it('shows plain text without a broken link when the build row has been pruned', () => {
    const wrapper = mountGitCard({
      task_id: 'b-old',
      ref: null,
      sha: null,
      commit_url: null,
      finished_at: null,
      exists: false,
    })

    expect(wrapper.find('[data-deployed-build]').exists()).toBe(false)
    expect(wrapper.get('[data-deployed-build-removed]').text()).toBe('History pruned')
    expect(wrapper.find('[data-deployed-commit]').exists()).toBe(false)
  })
})

describe('the event logs of the container', () => {
  it('are titled by its application and worker and follow and load its own events', async () => {
    const events = mountCard('w2').findComponent(ResourceEventsButton).props() as EventsProps

    expect([events.title, events.topic, events.scope]).toEqual([
      'Event Logs · Web · w2',
      'container-events:c1',
      'worker:w2:workload:container:c1',
    ])
    await events.load(7)
    expect(fetchContainerEvents).toHaveBeenCalledWith('demo', 'web', 'c1', 7)
  })
})

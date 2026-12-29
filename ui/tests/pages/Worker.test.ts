import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { watchState } from '@/lib/updates'
import Worker from '@/pages/Worker/index.vue'
import { fetchWorker, fetchWorkerMetrics } from '@/services/api'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { hostname: 'w1' } }),
  useRouter: () => ({ push: vi.fn() }),
}))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchWorkerMetrics: vi.fn(),
  fetchWorker: vi.fn(),
}))

const header = {
  props: ['worker', 'loadWorkerStatus'],
  template:
    '<button data-header @click="loadWorkerStatus()">{{ worker.hostname }}:{{ worker.status }}</button>',
}
const containerCard = {
  props: ['container', 'worker', 'loadWorkerStatus'],
  template:
    '<button data-container @click="loadWorkerStatus()">{{ container.application.name }}</button>',
}

const worker = (overrides: Record<string, unknown> = {}) => ({
  hostname: 'w1',
  address: '100.64.0.2',
  builds: false,
  registry: null,
  status: 'online',
  path: 'direct',
  containers: [{ id: 'c1', application: { name: 'web', project: { name: 'demo' } } }],
  ...overrides,
})

async function mountPage(options: { pending?: boolean } = {}) {
  const topics = followTopics({ pending: true, ...options })
  const wrapper = mount(Worker, {
    global: {
      stubs: {
        RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
        WorkerHeader: header,
        WorkerStackCard: { template: '<div data-stack-card />' },
        WorkerRegistryCard: { template: '<div data-registry-card />' },
        WorkerContainerCard: containerCard,
        WorkerKeptData: { template: '<div data-kept-data />' },
        SectionTitle: true,
      },
    },
  })
  await flushPromises()
  return { wrapper, topics }
}

// The first load is done: the state is given to the page, and then the load settles.
async function loaded(topics: Awaited<ReturnType<typeof mountPage>>['topics'], state = worker()) {
  topics.topic('worker:w1').push(state)
  topics.topic('worker:w1').loaded()
  await flushPromises()
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout'] })
  vi.mocked(fetchWorkerMetrics).mockReset()
  vi.mocked(fetchWorker).mockResolvedValue(worker() as never)
  vi.spyOn(console, 'error').mockImplementation(() => {})
})

afterEach(() => {
  vi.useRealTimers()
})

describe('what the page follows', () => {
  it('follows the worker of its hostname, loaded from its route, and stops when it goes away', async () => {
    const { wrapper, topics } = await mountPage()
    expect(watchState).toHaveBeenCalledWith(
      'worker:w1',
      expect.any(Function),
      expect.any(Function),
      expect.any(Function)
    )
    await topics.topic('worker:w1').load()
    expect(fetchWorker).toHaveBeenCalledWith('w1')

    wrapper.unmount()

    expect(topics.topic('worker:w1').stop).toHaveBeenCalledOnce()
  })

  it('has no timer of its own and does not fetch separate 1m metrics', async () => {
    const set = vi.spyOn(globalThis, 'setInterval')
    const { topics } = await mountPage()
    await loaded(topics)
    expect(set).not.toHaveBeenCalled()
    expect(fetchWorkerMetrics).not.toHaveBeenCalled()
  })
})

describe('loading', () => {
  it('shows a spinner until the worker has loaded, then the worker, stack, and containers', async () => {
    const { wrapper, topics } = await mountPage()
    expect(wrapper.text()).toContain('Loading worker...')

    await loaded(topics)

    expect(wrapper.text()).not.toContain('Loading worker...')
    expect(wrapper.find('[data-header]').text()).toBe('w1:online')
    expect(wrapper.find('[data-stack-card]').exists()).toBe(true)
    expect(wrapper.find('[data-registry-card]').exists()).toBe(false)
    expect(wrapper.findAll('[data-container]').map(found => found.text())).toEqual(['web'])
  })

  it('shows the registry card only when builds are enabled and registry info is present', async () => {
    const { wrapper, topics } = await mountPage()
    await loaded(
      topics,
      worker({
        builds: true,
        registry: {
          host: 'registry.red.int.example.test',
          cleaning: false,
          active_builds: [],
          images: [],
        },
      })
    )

    expect(wrapper.find('[data-registry-card]').exists()).toBe(true)
  })

  it('shows the kept data only when there is some', async () => {
    const { wrapper, topics } = await mountPage()
    for (const [kept_folders, shown] of [
      [null, false],
      [[], false],
      [[{ container_id: 'c1' }], true],
    ] as const) {
      await loaded(topics, worker({ kept_folders }))
      expect(wrapper.find('[data-kept-data]').exists()).toBe(shown)
    }
  })

  it('says a worker that is not there is not found', async () => {
    const { wrapper, topics } = await mountPage()

    topics.topic('worker:w1').failed(Object.assign(new Error('Worker not found'), { status: 404 }))
    await flushPromises()

    expect(wrapper.text()).toContain('Worker w1 not found')
  })

  it('says why any other failure happened', async () => {
    const { wrapper, topics } = await mountPage()

    topics.topic('worker:w1').failed(new Error('Failed to fetch worker'))
    await flushPromises()

    expect(wrapper.text()).toContain('Failed to load worker')
    expect(wrapper.text()).toContain('Failed to fetch worker')
  })
})

describe('what the manager pushes', () => {
  it('says a worker that is removed while the page is open is not found', async () => {
    const { wrapper, topics } = await mountPage()
    await loaded(topics)

    topics.topic('worker:w1').gone()
    await flushPromises()

    expect(wrapper.find('[data-header]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Worker w1 not found')
  })

  it('shows the worker it pushes, with its status and its containers now', async () => {
    const { wrapper, topics } = await mountPage()
    await loaded(topics)

    topics.topic('worker:w1').push(
      worker({
        status: 'rebooting',
        containers: [
          { id: 'c1', application: { name: 'web', project: { name: 'demo' } } },
          { id: 'c2', application: { name: 'api', project: { name: 'demo' } } },
        ],
      })
    )
    await flushPromises()

    expect(wrapper.find('[data-header]').text()).toBe('w1:rebooting')
    expect(wrapper.findAll('[data-container]').map(found => found.text())).toEqual(['web', 'api'])
  })

  it('shows what an action on the worker changed at once, without waiting for the push', async () => {
    const { wrapper, topics } = await mountPage()
    await loaded(topics)
    vi.mocked(fetchWorker).mockResolvedValue(worker({ status: 'rebooting' }) as never)

    await wrapper.get('[data-header]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-header]').text()).toBe('w1:rebooting')
  })

  it('shows what an action on a container changed at once, without waiting for the push', async () => {
    const { wrapper, topics } = await mountPage()
    await loaded(topics)
    vi.mocked(fetchWorker).mockResolvedValue(worker({ containers: [] }) as never)

    await wrapper.find('[data-container]').trigger('click')
    await flushPromises()

    expect(wrapper.findAll('[data-container]')).toHaveLength(0)
  })
})

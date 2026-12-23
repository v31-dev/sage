import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ActionButton from '@/components/ActionButton.vue'
import { watchState } from '@/lib/updates'
import Upgrade from '@/pages/Upgrade'
import {
  fetchMigrations,
  fetchRelease,
  fetchTasks,
  pauseSage,
  refreshRelease,
  type AppInfo,
  type QueueTask,
  type Release,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
const route = { query: {} as Record<string, string> }
vi.mock('vue-router', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => route,
}))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  refreshRelease: vi.fn(),
  fetchMigrations: vi.fn(),
  pauseSage: vi.fn(),
}))

const refresh = vi.mocked(refreshRelease)

function release(fetchedAt: string | null, overrides: Partial<Release> = {}): Release {
  return {
    version: '1.2.3',
    name: 'Sage 1.2.3',
    body: 'What changed',
    html_url: null,
    published_at: '2026-10-20T10:00:00Z',
    fetched_at: fetchedAt,
    ...overrides,
  }
}

function running(id: string, name = 'deploy'): QueueTask {
  return {
    task_id: id,
    name,
    scopes: [],
    params: {},
    labels: {},
    executor: 'app',
    status: 'running',
    queued_at: '2026-01-01T12:00:00',
    started_at: '2026-01-01T12:00:00',
    quiet: false,
    dropped_by_restart: false,
    after: null,
  }
}

async function mountPage(state: AppInfo['state'] = 'running', options: { pending?: boolean } = {}) {
  const topics = followTopics(options)
  const store = useAppStore()
  store.info = {
    version: '1.0.0',
    latest_version: '1.2.3',
    state,
    migration: null,
  } as AppInfo
  const wrapper = mount(Upgrade)
  await flushPromises()
  return { wrapper, topics }
}

const checkButton = (wrapper: Awaited<ReturnType<typeof mountPage>>['wrapper']) =>
  wrapper.findAll('button').find(button => button.text().includes('Check for updates'))!

beforeEach(() => {
  setActivePinia(createPinia())
  refresh.mockResolvedValue({ task_id: 't-refresh' })
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('what the page follows', () => {
  it('follows the release and the tasks, each loaded from its route', async () => {
    await mountPage()

    expect(watchState).toHaveBeenCalledWith('release', fetchRelease, expect.anything())
    expect(watchState).toHaveBeenCalledWith('tasks', fetchTasks, expect.anything())
  })

  it('stops following both when it goes away', async () => {
    const { wrapper, topics } = await mountPage()

    wrapper.unmount()

    expect(topics.topic('release').stop).toHaveBeenCalledOnce()
    expect(topics.topic('tasks').stop).toHaveBeenCalledOnce()
  })
})

describe('the release notes', () => {
  it('show a placeholder until the release has loaded, and then the release', async () => {
    const { wrapper, topics } = await mountPage('running', { pending: true })
    expect(wrapper.text()).not.toContain('Sage 1.2.3')

    topics.topic('release').push(release('t1'))
    topics.topic('release').loaded()
    await flushPromises()

    expect(wrapper.text()).toContain('Sage 1.2.3')
  })

  it('show the next release when the manager pushes one', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('release').push(release('t1'))

    topics.topic('release').push(release('t2', { name: 'Sage 1.3.0' }))
    await flushPromises()

    expect(wrapper.text()).toContain('Sage 1.3.0')
    expect(wrapper.text()).not.toContain('Sage 1.2.3')
  })

  it('say why they could not be loaded', async () => {
    const { wrapper, topics } = await mountPage('running', { pending: true })

    topics.topic('release').failed(new Error('No release known yet'))
    await flushPromises()

    expect(wrapper.text()).toContain('No release known yet')
  })

  it('show the release that the manager pushes after a first load that failed', async () => {
    const { wrapper, topics } = await mountPage('running', { pending: true })
    topics.topic('release').failed(new Error('No release known yet'))
    await flushPromises()

    topics.topic('release').push(release('t1', { name: 'Sage 1.2.4' }))
    await flushPromises()

    expect(wrapper.text()).not.toContain('No release known yet')
    expect(wrapper.text()).toContain('Sage 1.2.4')
  })
})

describe('checking for updates', () => {
  it('is over when a release fetched after the click is pushed', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('release').push(release('t1'))
    await flushPromises()

    await checkButton(wrapper).trigger('click')
    await flushPromises()
    expect(refresh).toHaveBeenCalledOnce()
    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()

    topics.topic('release').push(release('t2'))
    await flushPromises()
    expect(checkButton(wrapper).attributes('disabled')).toBeUndefined()
    expect(wrapper.text()).not.toContain('timed out')
  })

  it('goes on when the release that is pushed is the one it had', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('release').push(release('t1'))
    await flushPromises()
    await checkButton(wrapper).trigger('click')
    await flushPromises()

    topics.topic('release').push(release('t1', { name: 'Sage 1.2.3 again' }))
    await flushPromises()

    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()
  })

  it('takes the first release pushed when it had none', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('release').push(release(null))
    await flushPromises()
    await checkButton(wrapper).trigger('click')
    await flushPromises()

    topics.topic('release').push(release('t1'))
    await flushPromises()

    expect(checkButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('gives up after a minute', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('release').push(release('t1'))
    await flushPromises()
    await checkButton(wrapper).trigger('click')
    await flushPromises()

    await vi.advanceTimersByTimeAsync(59_000)
    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()
    await vi.advanceTimersByTimeAsync(1_000)

    expect(wrapper.text()).toContain('Refresh timed out. Please try again.')
    expect(checkButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('says why it failed, and does not time out afterwards', async () => {
    refresh.mockRejectedValue(new Error('Failed to refresh release'))
    const { wrapper } = await mountPage()

    await checkButton(wrapper).trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(61_000)

    expect(wrapper.text()).toContain('Failed to refresh release')
    expect(wrapper.text()).not.toContain('timed out')
    expect(checkButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('does not time out once it is over', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('release').push(release('t1'))
    await flushPromises()
    await checkButton(wrapper).trigger('click')
    await flushPromises()
    topics.topic('release').push(release('t2'))
    await flushPromises()

    await vi.advanceTimersByTimeAsync(61_000)

    expect(wrapper.text()).not.toContain('timed out')
  })

  it('does not cut a second check short with the timer of the first', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('release').push(release('t1'))
    await flushPromises()
    await checkButton(wrapper).trigger('click')
    await flushPromises()
    topics.topic('release').push(release('t2'))
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    await checkButton(wrapper).trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)
    expect(wrapper.text()).not.toContain('timed out')
    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()

    await vi.advanceTimersByTimeAsync(30_000)
    expect(wrapper.text()).toContain('Refresh timed out. Please try again.')
  })

  it('does not cut a check short with the timer of one that failed', async () => {
    refresh.mockRejectedValueOnce(new Error('Failed to refresh release'))
    const { wrapper } = await mountPage()
    await checkButton(wrapper).trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    await checkButton(wrapper).trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(30_000)

    expect(wrapper.text()).not.toContain('timed out')
    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()
  })

  it('ignores a late rejection from a timed-out check and keeps the next check busy with its own deadline', async () => {
    let rejectFirst!: (err: unknown) => void
    refresh
      .mockReturnValueOnce(
        new Promise((_resolve, reject) => {
          rejectFirst = reject
        })
      )
      .mockReturnValueOnce(new Promise(() => {}))
    const { wrapper } = await mountPage()

    // Start check A and let it time out while its HTTP request is still pending.
    await checkButton(wrapper).trigger('click')
    await vi.advanceTimersByTimeAsync(60_000)
    expect(wrapper.text()).toContain('Refresh timed out. Please try again.')
    expect(checkButton(wrapper).attributes('disabled')).toBeUndefined()

    // Start check B, then reject A late — B must stay busy without A's error or losing its own deadline.
    await checkButton(wrapper).trigger('click')
    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()
    rejectFirst(new Error('Stale network failure'))
    await flushPromises()

    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).not.toContain('Stale network failure')

    await vi.advanceTimersByTimeAsync(59_000)
    expect(checkButton(wrapper).attributes('disabled')).toBeDefined()
    await vi.advanceTimersByTimeAsync(1_000)
    expect(wrapper.text()).toContain('Refresh timed out. Please try again.')
    expect(checkButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('leaves no timer behind when the page goes away', async () => {
    const { wrapper } = await mountPage()
    await checkButton(wrapper).trigger('click')
    await flushPromises()

    wrapper.unmount()

    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('preparing to stop', () => {
  it('does not say it is safe until the queue is known', async () => {
    const { wrapper } = await mountPage('paused', { pending: true })
    expect(wrapper.text()).not.toContain('Safe to stop.')
    expect(wrapper.text()).toContain('Checking what is running')
  })

  it('waits for the running tasks, naming them for people', async () => {
    const { wrapper, topics } = await mountPage('paused')

    topics.topic('tasks').push({
      running: [
        { ...running('a', 'deploy_container'), labels: { Application: 'shop / web' } },
        running('b', 'backup'),
      ],
      queued: [],
    })
    await flushPromises()

    expect(wrapper.text()).toContain('Waiting for 2 running actions to finish')
    expect(wrapper.findAll('[data-running] li').map(item => item.text())).toEqual([
      'Deploy container · shop / web',
      'Backup',
    ])
    expect(wrapper.text()).not.toContain('Safe to stop.')
  })

  it('is safe to stop once none is running, and says what becomes of those not started yet', async () => {
    const { wrapper, topics } = await mountPage('paused')
    topics.topic('tasks').push({ running: [running('a')], queued: [] })

    topics.topic('tasks').push({
      running: [],
      queued: [
        { ...running('b', 'backup'), dropped_by_restart: true },
        { ...running('c', 'restore'), dropped_by_restart: true },
      ],
    })
    await flushPromises()

    expect(wrapper.text()).toContain('Safe to stop.')
    expect(wrapper.text()).toContain('2 waiting actions will be dropped.')
  })

  it('counts only the waiting actions a restart drops, and says nothing without any', async () => {
    const { wrapper, topics } = await mountPage('paused')
    const kept = [running('a', 'deploy'), running('b', 'prune_worker')]

    topics.topic('tasks').push({
      running: [],
      queued: [...kept, { ...running('c', 'backup'), dropped_by_restart: true }],
    })
    await flushPromises()
    expect(wrapper.get('[data-waiting]').text()).toBe('1 waiting action will be dropped.')

    topics.topic('tasks').push({ running: [], queued: kept })
    await flushPromises()
    expect(wrapper.text()).toContain('Safe to stop.')
    expect(wrapper.find('[data-waiting]').exists()).toBe(false)
  })

  it('says why the tasks could not be loaded instead of loading forever', async () => {
    const { wrapper, topics } = await mountPage('paused', { pending: true })

    topics.topic('tasks').failed(new Error('Network error'))
    await flushPromises()

    expect(wrapper.get('[data-tasks-error]').text()).toContain('Network error')
    expect(wrapper.text()).not.toContain('Checking what is running')
  })

  it('says nothing about tasks while Sage is running', async () => {
    const { wrapper, topics } = await mountPage('running')

    topics.topic('tasks').push({ running: [running('a')], queued: [] })
    await flushPromises()

    expect(wrapper.text()).not.toContain('Waiting for')
    expect(wrapper.text()).not.toContain('Safe to stop.')
  })
})

describe('pausing', () => {
  const pauseButton = (wrapper: Awaited<ReturnType<typeof mountPage>>['wrapper']) =>
    wrapper.findAll('button').find(button => button.text() === 'Pause')

  it('pauses Sage and offers to resume it', async () => {
    vi.mocked(pauseSage).mockResolvedValue({ state: 'paused' })
    const { wrapper } = await mountPage('running')

    await pauseButton(wrapper)!.trigger('click')
    await flushPromises()

    expect(useAppStore().info?.state).toBe('paused')
    expect(pauseButton(wrapper)).toBeUndefined()
    expect(wrapper.findAll('button').some(button => button.text() === 'Resume')).toBe(true)
  })

  it('is disabled while Sage is stopping, and says so', async () => {
    const { wrapper } = await mountPage('stopping')
    const pause = wrapper.findAllComponents(ActionButton).find(button => button.text() === 'Pause')!

    expect(pause.get('button').attributes('disabled')).toBeDefined()
    expect(pause.props('reason')).toBe('Sage is stopping.')
  })

  it('says why Sage could not be paused', async () => {
    vi.mocked(pauseSage).mockRejectedValue(new Error('A restore is in progress'))
    const { wrapper } = await mountPage('running')

    await pauseButton(wrapper)!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('A restore is in progress')
    expect(useAppStore().info?.state).toBe('running')
  })
})

describe('a link to a migration run', () => {
  afterEach(() => {
    route.query = {}
  })

  it('opens the migration logs on the run it names', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue([])
    route.query = { migration: 'r1' }
    await mountPage()
    expect(fetchMigrations).toHaveBeenCalledOnce()
  })

  it('is needed for the logs to open by themselves', async () => {
    vi.mocked(fetchMigrations).mockReset()
    await mountPage()
    expect(fetchMigrations).not.toHaveBeenCalled()
  })
})

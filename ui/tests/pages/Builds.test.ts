import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import Builds from '@/pages/Builds'
import { cancelBuild, type Build, type BuildsResponse, type Registry } from '@/services/api'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchBuilds: vi.fn(),
  cancelBuild: vi.fn(),
}))

// Confirmed as soon as it is clicked; what it would ask shows in its attributes.
const confirmation = {
  props: ['triggerText', 'title', 'body', 'onConfirm'],
  template:
    '<button data-confirmation :data-title="title" :data-body="body" @click="onConfirm()">{{ triggerText }}</button>',
}

const application = { id: 7, name: 'web', label: 'Web', project: { name: 'demo', label: 'Demo' } }
const SHA = '5'.repeat(40)

const build = (task_id: string, fields: Partial<Build> = {}): Build => ({
  task_id,
  status: 'succeeded',
  application,
  worker: 'w1',
  ref: 'main',
  sha: SHA,
  reason: null,
  queued_at: null,
  started_at: '2026-01-01T12:00:00',
  finished_at: '2026-01-01T12:01:05',
  deploys: [],
  ...fields,
})

const registry = (fields: Partial<Registry> = {}): Registry => ({
  worker: 'w1',
  host: 'registry.red.int.example.test',
  status: 'running',
  images: [
    {
      repository: '7',
      tag: `${SHA}-${'h'.repeat(64)}`,
      digest: `sha256:${'cd'.repeat(32)}`,
      application,
      build: 'b1',
      built_at: '2026-01-01T12:01:05',
    },
  ],
  ...fields,
})

const queued = build('b3', {
  status: 'queued',
  ref: null,
  sha: null,
  queued_at: '2026-01-01T12:05:00',
  started_at: null,
  finished_at: null,
  deploys: [
    { task_id: 'd1', worker: 'w1' },
    { task_id: 'd2', worker: 'w2' },
  ],
})
const running = build('b2', { status: 'running', ref: '', finished_at: null })

function shown(state: BuildsResponse) {
  const topics = followTopics()
  const wrapper = mount(Builds, {
    global: {
      stubs: {
        ConfirmationButton: confirmation,
        BuildLogsButton: true,
        RouterLink: RouterLinkStub,
      },
    },
  })
  topics.topic('builds').push(state)
  return { wrapper, topics }
}

const rows = (wrapper: ReturnType<typeof shown>['wrapper']) => wrapper.findAll('[data-build]')

beforeEach(() => {
  vi.mocked(cancelBuild).mockReset()
  vi.mocked(toast.success).mockReset()
})

describe('the Builds page', () => {
  it('shows each registry with its state and its images', async () => {
    const { wrapper } = shown({
      registries: [
        registry(),
        registry({
          worker: 'w2',
          host: 'registry.blue.int.example.test',
          status: null,
          images: [],
        }),
      ],
      active: [],
      finished: [],
    })
    await flushPromises()

    const [red, blue] = wrapper.findAll('[data-registry]')
    expect(red!.text()).toContain('registry.red.int.example.test')
    expect(red!.text()).toContain('Running')
    expect(red!.get('[data-image]').text()).toContain('Demo / Web')
    expect(red!.get('[data-image]').text()).toContain(SHA.slice(0, 12))
    expect(blue!.text()).toContain('Not known yet')
    expect(blue!.text()).toContain('No images')
  })

  it('says when no worker runs builds', async () => {
    const { wrapper } = shown({ registries: [], active: [], finished: [] })
    await flushPromises()

    expect(wrapper.find('[data-no-registries]').exists()).toBe(true)
    expect(wrapper.text()).toContain('No builds')
  })

  it('lists the builds running and queued in their turn, then those that ended', async () => {
    const failed = build('b0', { status: 'failed', reason: 'out of memory on worker w1' })
    const { wrapper } = shown({
      registries: [],
      active: [running, queued],
      finished: [build('b1'), failed],
    })
    await flushPromises()

    expect(rows(wrapper).map(row => row.attributes('data-build'))).toEqual(['b2', 'b3', 'b1', 'b0'])
    const [building, waiting, built, broken] = rows(wrapper)
    expect(building!.text()).toContain('Building')
    expect(building!.get('[data-commit]').text()).toContain('Default branch')
    expect(waiting!.text()).toContain('Queued')
    expect(waiting!.get('[data-deploys]').text()).toBe('Deploys waiting on w1, w2')
    expect(built!.text()).toContain('Built')
    expect(built!.text()).toContain('Ran1:05 min')
    expect(broken!.get('[data-reason]').text()).toBe('out of memory on worker w1')
  })

  it('offers Cancel only for a build queued or running, as the manager takes it', async () => {
    const { wrapper } = shown({
      registries: [],
      active: [running, queued],
      finished: [build('b1'), build('b0', { status: 'cancelled', reason: 'it was cancelled' })],
    })
    await flushPromises()

    expect(rows(wrapper).map(row => row.find('[data-confirmation]').exists())).toEqual([
      true,
      true,
      false,
      false,
    ])
  })

  it('confirms a Cancel first, then shows a running build cancelling until it ends', async () => {
    vi.mocked(cancelBuild).mockResolvedValue({ outcome: 'cancelling' })
    const { wrapper, topics } = shown({ registries: [], active: [running], finished: [] })
    await flushPromises()

    const button = wrapper.get('[data-confirmation]')
    expect(button.attributes('data-title')).toBe('Cancel build')
    expect(button.attributes('data-body')).toContain('Demo / Web')
    await button.trigger('click')
    await flushPromises()

    expect(cancelBuild).toHaveBeenCalledWith('b2')
    expect(toast.success).toHaveBeenCalledWith('Cancelling build')
    expect(rows(wrapper)[0]!.text()).toContain('Cancelling')
    expect(wrapper.find('[data-confirmation]').exists()).toBe(false)

    topics.topic('builds').push({ registries: [], active: [running], finished: [] })
    await flushPromises()
    expect(rows(wrapper)[0]!.text()).toContain('Cancelling')

    topics.topic('builds').push({
      registries: [],
      active: [],
      finished: [build('b2', { status: 'cancelled', reason: 'it was cancelled' })],
    })
    await flushPromises()
    expect(rows(wrapper)[0]!.text()).toContain('Cancelled')
  })

  it('takes a queued build off the list once it is cancelled', async () => {
    vi.mocked(cancelBuild).mockResolvedValue({ outcome: 'removed' })
    const { wrapper } = shown({ registries: [], active: [queued], finished: [build('b1')] })
    await flushPromises()

    await wrapper.get('[data-confirmation]').trigger('click')
    await flushPromises()

    expect(toast.success).toHaveBeenCalledWith('Build cancelled')
    expect(rows(wrapper).map(row => row.attributes('data-build'))).toEqual(['b1'])
  })
})

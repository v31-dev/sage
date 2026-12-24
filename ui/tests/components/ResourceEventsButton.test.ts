import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ResourceEventsButton from '@/components/ResourceEventsButton.vue'
import { containerEventDetails, formatContainerEventOption } from '@/lib/events'
import { formatDate } from '@/lib/utils'
import { fetchTaskHistory, type ContainerEvent, type FinishedTask } from '@/services/api'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchTaskHistory: vi.fn(),
}))

const TOPIC = 'container-events:c1'
const inline = { template: '<div><slot /></div>' }
const Select = {
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div data-select :data-selected="modelValue"><slot /></div>',
}
const stubs = {
  // A click inside opens the dialog, as its trigger does.
  Dialog: {
    props: ['open'],
    emits: ['update:open'],
    template: '<div @click="$emit(\'update:open\', true)"><slot /></div>',
  },
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: { template: '<h2 data-title><slot /></h2>' },
  DialogDescription: inline,
  StateIndicator: {
    props: ['state', 'label'],
    template: '<span data-indicator :data-state="state">{{ label }}</span>',
  },
  SelectTrigger: inline,
  SelectContent: inline,
  SelectValue: inline,
  SelectItem: { template: '<div data-item><slot /><slot name="trailing" /></div>' },
  Select,
  TaskLogs: { props: ['taskId'], template: '<div data-logs>{{ taskId }}</div>' },
}

let ids = 1000

// Each made older than the last, so a list made in order comes newest first, as the manager sends it; a newer one is
// given its id.
const event = (
  task: string | null,
  action = 'deploy',
  transition = 'succeeded',
  reason: Record<string, unknown> | null = null,
  id = --ids
): ContainerEvent => ({
  id,
  action,
  transition,
  operation_id: 'o1',
  reason,
  task_id: task,
  task: null,
  created_at: '2026-01-01T12:00:00',
})

function setup(load: (afterId?: number) => Promise<ContainerEvent[]> = vi.fn()) {
  return mount(ResourceEventsButton<ContainerEvent>, {
    props: {
      title: 'Event Logs · Web · w1',
      topic: TOPIC,
      scope: 'worker:w1:container:c1',
      load,
      formatOption: formatContainerEventOption,
      details: containerEventDetails,
    },
    global: { stubs },
  })
}

async function open(wrapper: ReturnType<typeof setup>) {
  await wrapper
    .findAll('button')
    .find(button => button.text().includes('Event Logs'))!
    .trigger('click')
  await flushPromises()
}

// The dialog opened, and the events the manager sends it.
async function listing(events: ContainerEvent[]) {
  const topics = followTopics()
  const wrapper = setup()
  await open(wrapper)
  topics.topic(TOPIC).push(events)
  await flushPromises()
  return { wrapper, topics }
}

const finishedTask = (
  taskId: string,
  scope: string,
  finishedAt: string,
  times = { queued_at: finishedAt, started_at: finishedAt }
): FinishedTask => ({
  task_id: taskId,
  name: 'deploy',
  scopes: [scope],
  params: {},
  labels: {},
  executor: 'main',
  status: 'completed',
  created_at: times.queued_at,
  started_at: times.started_at,
  updated_at: finishedAt,
  finished_at: finishedAt,
})

const selected = (wrapper: ReturnType<typeof setup>) =>
  wrapper.get('[data-select]').attributes('data-selected')

describe('the event logs', () => {
  it('follow the events and the finished tasks only while open, and show the newest task with its outcome, ID and times', async () => {
    const times = { queued_at: '2026-01-01T12:00:00', started_at: '2026-01-01T12:00:02' }
    const topics = followTopics()
    const wrapper = setup()
    expect(topics.followed).toEqual([])

    await open(wrapper)
    topics
      .topic(TOPIC)
      .push([{ ...event('t2', 'stop', 'failed'), task: { ...times, finished_at: null } }])
    topics.topic(TOPIC).push([event('t1')])
    await flushPromises()

    expect(wrapper.get('[data-title]').text()).toBe('Event Logs · Web · w1')
    expect(wrapper.get('[data-log-dialog-run]').text().replace(/\s+/g, ' ')).toBe(
      `Task t2 · Queued ${formatDate(times.queued_at)} · waited 2 secs · started ${formatDate(times.started_at)}`
    )
    expect(wrapper.get('[data-indicator]').text()).toBe('failed')
    expect(wrapper.get('[data-indicator]').attributes('data-state')).toBe('error')
    expect(wrapper.get('[data-logs]').text()).toBe('t2')

    const finishedAt = '2026-01-01T12:00:07'
    topics
      .topic('task-history')
      .push([
        finishedTask('t9', 'worker:w2:container:c9', finishedAt),
        finishedTask('t2', 'worker:w1:container:c1', finishedAt, times),
      ])
    await flushPromises()
    expect(wrapper.get('[data-log-dialog-run]').text().replace(/\s+/g, ' ')).toBe(
      `Task t2 · Queued ${formatDate(times.queued_at)} · waited 2 secs · started ${formatDate(times.started_at)} · ran 5 secs · finished ${formatDate(finishedAt)}`
    )

    wrapper.findComponent({ name: 'LogDialog' }).vm.$emit('update:open', false)
    await flushPromises()
    expect(topics.topic(TOPIC).stop).toHaveBeenCalledOnce()
    expect(topics.topic('task-history').stop).toHaveBeenCalledOnce()
  })

  it('list each operation once, by its newest event, and each event without a task, and name them', async () => {
    const { wrapper } = await listing([
      event('t1', 'deploy', 'succeeded'),
      event('t1', 'deploy', 'admitted'),
      event('t2', 'reboot_start', 'succeeded'),
      event('t0', 'backup_preserve', 'failed'),
      event(null, 'deploy', 'interrupted'),
    ])

    expect(wrapper.findAll('[data-item]').map(item => item.text())).toEqual([
      expect.stringContaining('Deploy succeeded'),
      expect.stringContaining('Start after restart succeeded'),
      expect.stringContaining('Automatic backup failed'),
      expect.stringContaining('Deploy interrupted'),
    ])
  })

  it('name a health change by what it was, with no badge, details or logs for it', async () => {
    const { wrapper } = await listing([
      event(null, 'health', 'observed', { health: 'healthy' }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: 3 }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: 1 }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: null }),
    ])

    expect(wrapper.findAll('[data-item]').map(item => item.text().split(' · ')[1])).toEqual([
      'Health: healthy again',
      'Health: unhealthy, failed 3 times in a row',
      'Health: unhealthy, failed once',
      'Health: unhealthy',
    ])
    expect(wrapper.find('[data-indicator]').exists()).toBe(false)
    expect(wrapper.find('[data-log-dialog-info]').exists()).toBe(false)
    expect(wrapper.find('[data-log-dialog-run]').exists()).toBe(false)
    expect(wrapper.find('[data-logs]').exists()).toBe(false)
    expect(wrapper.get('[data-no-logs]').text()).toContain('no task logs')
  })

  it('show the details and logs of the event chosen', async () => {
    const { wrapper } = await listing([
      event(null, 'health', 'observed', { health: 'healthy' }),
      event('t1', 'deploy', 'failed', { error: 'image pull failed' }),
    ])

    wrapper.findComponent(Select).vm.$emit('update:modelValue', 't1')
    await flushPromises()

    expect(wrapper.get('[data-logs]').text()).toBe('t1')
    expect(wrapper.get('[data-log-dialog-id]').text()).toContain('t1')
    expect(wrapper.get('[data-log-dialog-info] [data-event-reason]').text()).toContain(
      'image pull failed'
    )
  })

  it('load the newest events, then those after the newest held, and the newest finished tasks of its scope', async () => {
    const topics = followTopics()
    vi.mocked(fetchTaskHistory).mockResolvedValue({ tasks: [], total: 0 })
    const load = vi.fn(async (afterId?: number) =>
      afterId === undefined ? [event('t1', 'deploy', 'succeeded', null, 900)] : []
    )
    await open(setup(load))

    await topics.topic(TOPIC).load()
    topics.topic(TOPIC).push([event('t2', 'stop', 'admitted', null, 2000)])
    await topics.topic(TOPIC).load()
    expect(load.mock.calls).toEqual([[undefined], [2000]])

    await topics.topic('task-history').load()
    expect(fetchTaskHistory).toHaveBeenCalledWith({ scope: 'worker:w1:container:c1', limit: 100 })
  })

  it('show empty and error states cleanly', async () => {
    const { wrapper: empty } = await listing([])
    expect(empty.get('[data-empty]').text()).toContain('No events recorded yet')

    const topics = followTopics({ pending: true })
    const failing = setup()
    await open(failing)
    topics.topic(TOPIC).failed(new Error('Network error'))
    await flushPromises()
    expect(failing.get('[data-error]').text()).toBe('Network error')
  })

  it('add each event sent in the order they were recorded, keeping the run chosen', async () => {
    const { wrapper, topics } = await listing([event('t1', 'deploy', 'admitted')])
    topics.topic(TOPIC).push([event('t3', 'stop', 'admitted', null, 3000)])
    topics.topic(TOPIC).push([event('t2', 'reset', 'admitted', null, 2000)])
    await flushPromises()

    expect(selected(wrapper)).toBe('t1')
    expect(wrapper.findAll('[data-item]').map(item => item.text().split(' · ')[1])).toEqual([
      'Stop admitted',
      'Reset admitted',
      'Deploy admitted',
    ])
  })

  it('choose the newest run again on opening', async () => {
    const { wrapper, topics } = await listing([event('t2'), event('t1')])
    wrapper.findComponent(Select).vm.$emit('update:modelValue', 't1')
    await flushPromises()
    wrapper.findComponent({ name: 'LogDialog' }).vm.$emit('update:open', false)
    await flushPromises()

    await open(wrapper)
    const reopened = topics.followed.filter(entry => entry.topic === TOPIC)[1]!
    reopened.push([event('t2', 'deploy', 'succeeded', null, 5000), event('t1')])
    await flushPromises()
    expect(selected(wrapper)).toBe('t2')
  })

  // The dialog opened on the events its first load returns.
  async function loaded(load: () => Promise<ContainerEvent[]>) {
    const topics = followTopics()
    const wrapper = setup(load)
    await open(wrapper)
    await topics.topic(TOPIC).load()
    await flushPromises()
    return { wrapper, topics }
  }

  it('mark the runs that came while open until each is chosen, with a dot on the dropdown until it is opened', async () => {
    const { wrapper, topics } = await loaded(async () => [event('t1')])
    const marked = () =>
      wrapper
        .findAll('[data-item]')
        .filter(item => item.find('[data-new-mark]').exists())
        .map(item =>
          item
            .text()
            .split(' · ')[1]!
            .replace(/\s*New$/, '')
        )
    expect(marked()).toEqual([])
    expect(wrapper.find('[data-new-dot]').exists()).toBe(false)

    topics.topic(TOPIC).push([event('t2', 'stop', 'admitted', null, 3000)])
    await flushPromises()
    expect(selected(wrapper)).toBe('t1')
    expect(marked()).toEqual(['Stop admitted'])
    expect(wrapper.find('[data-new-dot]').exists()).toBe(true)

    wrapper.findComponent(Select).vm.$emit('update:open', true)
    await flushPromises()
    expect(wrapper.find('[data-new-dot]').exists()).toBe(false)
    expect(marked()).toEqual(['Stop admitted'])

    wrapper.findComponent(Select).vm.$emit('update:modelValue', 't2')
    await flushPromises()
    expect(marked()).toEqual([])
  })

  it('forget the runs that came once closed', async () => {
    const events = [event('t1')]
    const { wrapper, topics } = await loaded(async () => events)
    const newer = event('t2', 'stop', 'admitted', null, 3000)
    topics.topic(TOPIC).push([newer])
    await flushPromises()
    wrapper.findComponent({ name: 'LogDialog' }).vm.$emit('update:open', false)
    await flushPromises()

    events.unshift(newer)
    await open(wrapper)
    await topics.followed.filter(entry => entry.topic === TOPIC)[1]!.load()
    await flushPromises()
    expect(wrapper.findAll('[data-item]')).toHaveLength(2)
    expect(wrapper.find('[data-new-mark]').exists()).toBe(false)
  })
})

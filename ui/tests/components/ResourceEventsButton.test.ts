import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ResourceEventsButton from '@/components/ResourceEventsButton.vue'
import { containerEventDetails, formatContainerEventOption } from '@/lib/events'
import { formatDate } from '@/lib/utils'
import type { ContainerEvent } from '@/services/api'

const inline = { template: '<div><slot /></div>' }
const Select = {
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div data-select :data-selected="modelValue"><slot /></div>',
}
const stubs = {
  Dialog: inline,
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
  SelectItem: { template: '<div data-item><slot /></div>' },
  Select,
  TaskLogs: { props: ['taskId'], template: '<div data-logs>{{ taskId }}</div>' },
}

let ids = 0

// The newest come first, as the manager sends them.
const event = (
  task: string | null,
  action = 'deploy',
  transition = 'succeeded',
  reason: Record<string, unknown> | null = null
): ContainerEvent => ({
  id: ++ids,
  action,
  transition,
  operation_id: 'o1',
  reason,
  task_id: task,
  task: null,
  created_at: '2026-01-01T12:00:00',
})

function setup(load: () => Promise<ContainerEvent[]>) {
  return mount(ResourceEventsButton<ContainerEvent>, {
    props: {
      title: 'Event Logs · Web · w1',
      load,
      formatOption: formatContainerEventOption,
      details: containerEventDetails,
    },
    global: { stubs },
  })
}

const listing = (events: ContainerEvent[]) => setup(vi.fn(async () => events))

async function open(wrapper: ReturnType<typeof setup>) {
  await wrapper
    .findAll('button')
    .find(button => button.text().includes('Event Logs'))!
    .trigger('click')
  await flushPromises()
}

describe('the event logs', () => {
  it('load on demand and show the newest task with its outcome, ID and times', async () => {
    const times = {
      queued_at: '2026-01-01T12:00:00',
      started_at: '2026-01-01T12:00:02',
      finished_at: '2026-01-01T12:00:07',
    }
    const load = vi.fn(async () => [{ ...event('t2', 'stop', 'failed'), task: times }, event('t1')])
    const wrapper = setup(load)

    expect(load).not.toHaveBeenCalled()
    await open(wrapper)

    expect(load).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-title]').text()).toBe('Event Logs · Web · w1')
    expect(wrapper.get('[data-log-dialog-run]').text().replace(/\s+/g, ' ')).toBe(
      `Task t2 · Queued ${formatDate(times.queued_at)} · waited 2 secs · started ${formatDate(times.started_at)} · ran 5 secs · finished ${formatDate(times.finished_at)}`
    )
    expect(wrapper.get('[data-indicator]').text()).toBe('failed')
    expect(wrapper.get('[data-indicator]').attributes('data-state')).toBe('error')
    expect(wrapper.get('[data-logs]').text()).toBe('t2')
  })

  it('list each operation once, by its newest event, and each event without a task, and name them', async () => {
    const wrapper = listing([
      event('t1', 'deploy', 'succeeded'),
      event('t1', 'deploy', 'admitted'),
      event('t2', 'reboot_start', 'succeeded'),
      event('t0', 'backup_preserve', 'failed'),
      event(null, 'deploy', 'interrupted'),
    ])

    await open(wrapper)

    expect(wrapper.findAll('[data-item]').map(item => item.text())).toEqual([
      expect.stringContaining('Deploy succeeded'),
      expect.stringContaining('Start after reboot succeeded'),
      expect.stringContaining('Automatic backup failed'),
      expect.stringContaining('Deploy interrupted'),
    ])
  })

  it('name a health change by what it was, with no badge, details or logs for it', async () => {
    const wrapper = listing([
      event(null, 'health', 'observed', { health: 'healthy' }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: 3 }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: 1 }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: null }),
    ])

    await open(wrapper)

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
    const wrapper = listing([
      event(null, 'health', 'observed', { health: 'healthy' }),
      event('t1', 'deploy', 'failed', { error: 'image pull failed' }),
    ])
    await open(wrapper)

    wrapper.findComponent(Select).vm.$emit('update:modelValue', 't1')
    await flushPromises()

    expect(wrapper.get('[data-logs]').text()).toBe('t1')
    expect(wrapper.get('[data-log-dialog-id]').text()).toContain('t1')
    expect(wrapper.get('[data-log-dialog-info] [data-event-reason]').text()).toContain(
      'image pull failed'
    )
  })

  it('show empty and error states cleanly', async () => {
    const empty = listing([])
    await open(empty)
    expect(empty.get('[data-empty]').text()).toContain('No events recorded yet')

    const failing = setup(async () => {
      throw new Error('Network error')
    })
    await open(failing)
    expect(failing.get('[data-error]').text()).toBe('Network error')
  })

  it('show the newest load when an earlier one answers last', async () => {
    let first!: (value: ContainerEvent[]) => void
    const load = vi
      .fn<() => Promise<ContainerEvent[]>>()
      .mockReturnValueOnce(new Promise(resolve => (first = resolve)))
      .mockResolvedValueOnce([event('new')])
    const wrapper = setup(load)

    await open(wrapper)
    await open(wrapper)
    first([event('old')])
    await flushPromises()

    expect(wrapper.get('[data-select]').attributes('data-selected')).toBe('new')
    expect(wrapper.get('[data-logs]').text()).toBe('new')
  })
})

import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EventLogsButton from '@/pages/Application/EventLogsButton.vue'
import type { Container, ContainerEvent } from '@/services/api'

const inline = { template: '<div><slot /></div>' }
const stubs = {
  Dialog: inline,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
  SelectTrigger: inline,
  SelectContent: inline,
  SelectValue: inline,
  SelectItem: { template: '<div data-item><slot /></div>' },
  Select: {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<div data-select><slot /></div>',
  },
  TaskLogs: {
    props: ['taskId'],
    template: '<div data-logs>{{ taskId }}</div>',
  },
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
  created_at: '2026-01-01T12:00:00',
})

function setup(events: ContainerEvent[]) {
  const container = { id: 'c1', worker: { hostname: 'w1' }, events } as unknown as Container
  return mount(EventLogsButton, { props: { container }, global: { stubs } })
}

async function open(wrapper: ReturnType<typeof setup>) {
  await wrapper
    .findAll('button')
    .find(button => button.text().includes('Event Logs'))!
    .trigger('click')
  await flushPromises()
}

describe('the event logs', () => {
  it('show the newest operation at first: its task', async () => {
    const wrapper = setup([event('t2', 'stop'), event('t1')])

    await open(wrapper)

    expect(wrapper.get('[data-logs]').text()).toBe('t2')
  })

  it('list each operation once, by its newest event, and each event without a task, and name them', async () => {
    const wrapper = setup([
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

  it('name a health change by what it was, and show no logs for it', async () => {
    const wrapper = setup([
      event(null, 'health', 'observed', { health: 'healthy' }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: 3 }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: 1 }),
      event(null, 'health', 'observed', { health: 'unhealthy', failing_streak: null }),
    ])

    await open(wrapper)

    expect(wrapper.findAll('[data-item]').map(item => item.text().split(' - ')[1])).toEqual([
      'Health: healthy again',
      'Health: unhealthy, failed 3 times in a row',
      'Health: unhealthy, failed once',
      'Health: unhealthy',
    ])
    expect(wrapper.find('[data-logs]').exists()).toBe(false)
  })

  it('show the logs of an operation chosen after a health change', async () => {
    const wrapper = setup([event(null, 'health', 'observed', { health: 'healthy' }), event('t1')])
    await open(wrapper)

    wrapper.findComponent(stubs.Select).vm.$emit('update:modelValue', 't1')
    await flushPromises()

    expect(wrapper.get('[data-logs]').text()).toBe('t1')
  })

  it('show the operation chosen', async () => {
    const wrapper = setup([event('t2', 'stop'), event('t1')])
    await open(wrapper)

    wrapper.findComponent(stubs.Select).vm.$emit('update:modelValue', 't1')
    await flushPromises()

    expect(wrapper.get('[data-logs]').text()).toBe('t1')
  })

  it('show nothing for a container without events', async () => {
    const wrapper = setup([])

    await open(wrapper)

    expect(wrapper.find('[data-logs]').exists()).toBe(false)
  })
})

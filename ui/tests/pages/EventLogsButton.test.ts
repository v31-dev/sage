import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import EventLogsButton from '@/pages/Application/EventLogsButton.vue'
import { fetchContainerEvents, type Container, type ContainerEvent } from '@/services/api'

vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchContainerEvents: vi.fn(),
}))

const inline = { template: '<div><slot /></div>' }
const stubs = {
  Dialog: inline,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: { template: '<h2 data-title><slot /></h2>' },
  DialogDescription: inline,
  CopyButton: { props: ['text'], template: '<button data-copy :data-text="text" />' },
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

function setup(events: ContainerEvent[] = []) {
  vi.mocked(fetchContainerEvents).mockResolvedValue(events)
  const container = {
    id: 'c1',
    worker: { hostname: 'w1', subdomain: 'red' },
    application: { name: 'web', label: 'Web', project: { name: 'demo', label: 'Demo' } },
  } as unknown as Container
  return mount(EventLogsButton, { props: { container }, global: { stubs } })
}

async function open(wrapper: ReturnType<typeof setup>) {
  await wrapper
    .findAll('button')
    .find(button => button.text().includes('Event Logs'))!
    .trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.mocked(fetchContainerEvents).mockReset()
})

describe('the event logs', () => {
  it('fetches events on demand and shows the newest task with a copyable task ID', async () => {
    const wrapper = setup([event('t2', 'stop'), event('t1')])

    expect(fetchContainerEvents).not.toHaveBeenCalled()
    await open(wrapper)

    expect(fetchContainerEvents).toHaveBeenCalledWith('demo', 'web', 'c1')
    expect(wrapper.get('[data-title]').text()).toBe('Event Logs · w1')
    expect(wrapper.get('[data-log-dialog-id]').text()).toContain('t2')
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

  it('name a health change by what it was, and show a clean no-logs message for it', async () => {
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
    expect(wrapper.get('[data-no-logs]').text()).toContain('no task logs')
  })

  it('show the logs of an operation chosen after a health change', async () => {
    const wrapper = setup([event(null, 'health', 'observed', { health: 'healthy' }), event('t1')])
    await open(wrapper)

    wrapper.findComponent(stubs.Select).vm.$emit('update:modelValue', 't1')
    await flushPromises()

    expect(wrapper.get('[data-logs]').text()).toBe('t1')
    expect(wrapper.get('[data-log-dialog-id]').text()).toContain('t1')
  })

  it('show empty and error states cleanly', async () => {
    const empty = setup([])
    await open(empty)
    expect(empty.get('[data-empty]').text()).toContain('No events recorded yet')

    vi.mocked(fetchContainerEvents).mockRejectedValueOnce(new Error('Network error'))
    const failing = mount(EventLogsButton, {
      props: {
        container: {
          id: 'c1',
          worker: { hostname: 'w1', subdomain: 'red' },
          application: { name: 'web', label: 'Web', project: { name: 'demo', label: 'Demo' } },
        } as unknown as Container,
      },
      global: { stubs },
    })
    await open(failing)
    expect(failing.get('[data-error]').text()).toBe('Network error')
  })
})

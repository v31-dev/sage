import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WorkerEventsButton from '@/pages/Worker/WorkerEventsButton.vue'
import { fetchWorkerEvents, type WorkerEvent } from '@/services/api'

vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchWorkerEvents: vi.fn(),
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
const workerEvent = (
  task: string | null,
  action = 'infrastructure',
  transition = 'succeeded',
  reason: Record<string, unknown> | null = null
): WorkerEvent => ({
  id: ++ids,
  action,
  transition,
  operation_id: null,
  reason,
  task_id: task,
  created_at: '2026-01-01T12:00:00',
})

async function open(wrapper: ReturnType<typeof mount>) {
  await wrapper
    .findAll('button')
    .find(button => button.text().includes('Event Logs'))!
    .trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.mocked(fetchWorkerEvents).mockReset()
})

describe('WorkerEventsButton', () => {
  it('loads worker events on demand, deduplicates by task, and displays task logs + copyable ID', async () => {
    vi.mocked(fetchWorkerEvents).mockResolvedValue([
      workerEvent('t2', 'reboot', 'succeeded'),
      workerEvent('t2', 'reboot', 'admitted'),
      workerEvent(null, 'connectivity', 'observed', { from: 'online', to: 'offline' }),
    ])
    const wrapper = mount(WorkerEventsButton, {
      props: { hostname: 'w1' },
      global: { stubs },
    })

    await open(wrapper)

    expect(fetchWorkerEvents).toHaveBeenCalledWith('w1')
    expect(wrapper.get('[data-title]').text()).toBe('Event Logs · w1')
    expect(wrapper.get('[data-log-dialog-id]').text()).toContain('t2')
    expect(wrapper.get('[data-logs]').text()).toBe('t2')
    expect(wrapper.findAll('[data-item]').map(item => item.text())).toEqual([
      expect.stringContaining('Restart succeeded'),
      expect.stringContaining('Connectivity: online → offline'),
    ])
  })

  it('handles taskless events, empty history, and load errors', async () => {
    vi.mocked(fetchWorkerEvents).mockResolvedValueOnce([
      workerEvent(null, 'connectivity', 'observed', { from: 'offline', to: 'online' }),
    ])
    const observed = mount(WorkerEventsButton, { props: { hostname: 'w1' }, global: { stubs } })
    await open(observed)
    expect(observed.find('[data-logs]').exists()).toBe(false)
    expect(observed.get('[data-no-logs]').text()).toContain('no task logs')
    expect(observed.get('[data-event-reason]').text()).toContain('from: offline · to: online')

    vi.mocked(fetchWorkerEvents).mockResolvedValueOnce([])
    const empty = mount(WorkerEventsButton, { props: { hostname: 'w1' }, global: { stubs } })
    await open(empty)
    expect(empty.get('[data-empty]').text()).toContain('No events recorded yet')

    vi.mocked(fetchWorkerEvents).mockRejectedValueOnce(new Error('Worker gone'))
    const errored = mount(WorkerEventsButton, { props: { hostname: 'w1' }, global: { stubs } })
    await open(errored)
    expect(errored.get('[data-error]').text()).toBe('Worker gone')
  })
})

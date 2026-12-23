import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LogDialog from '@/components/LogDialog.vue'
import MigrationLogsButton from '@/pages/Upgrade/MigrationLogsButton.vue'
import { fetchMigrations, type MigrationRun } from '@/services/api'
import { desktop } from '../helpers/desktop'

vi.mock('@/composables/useDesktop', () => import('../helpers/desktop'))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchMigrations: vi.fn(),
}))

const inline = { template: '<div><slot /></div>' }
const stubs = {
  Dialog: inline,
  DialogTrigger: inline,
  DialogContent: inline,
  DialogHeader: inline,
  DialogTitle: inline,
  DialogDescription: inline,
  DialogFooter: inline,
  StateIndicator: { props: ['label'], template: '<span data-indicator>{{ label }}</span>' },
  SelectTrigger: inline,
  SelectContent: inline,
  SelectValue: inline,
  SelectItem: { props: ['value'], template: '<div data-item :data-value="value"><slot /></div>' },
  Select: {
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<div data-select :data-selected="modelValue"><slot /></div>',
  },
}

const ACTION =
  'Worker [w1] - Run command to stop [shop-web].\n###\ndocker compose -f /opt/sage/applications/shop-web/docker-compose.yml down\n###'

function migration(run: string, fields: Partial<MigrationRun> = {}): MigrationRun {
  return {
    run,
    trigger: 'boot',
    release: '0.2.0',
    at: '2026-02-01T00:00:00',
    outcome: 'applied',
    actions: 1,
    lines: [
      {
        ts: '2026-02-01T00:00:00',
        level: 'INFO',
        message: 'Kept [2] applications with their ids.',
      },
      { ts: '2026-02-01T00:00:01', level: 'CRITICAL', message: ACTION },
    ],
    ...fields,
  }
}

const runs = [
  migration('b', { outcome: 'refused', release: '0.3.0' }),
  migration('a', { trigger: 'restore', at: '2026-01-01T00:00:00' }),
]

// The list's two renderings: tables, and cards (each card a shadcn Card).
const views = (wrapper: { findAll: (selector: string) => unknown[] }) => [
  wrapper.findAll('table').length,
  wrapper.findAll('[data-slot="card"]').length,
]

async function opened() {
  const wrapper = mount(MigrationLogsButton, { global: { stubs } })
  await wrapper
    .findAll('button')
    .find(button => button.text().includes('Migration Logs'))!
    .trigger('click')
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  desktop.value = true
  vi.mocked(fetchMigrations).mockReset()
})

describe('the migration logs', () => {
  it("render a run's lines as one table on a wide window and only as cards on a narrow one", async () => {
    vi.mocked(fetchMigrations).mockResolvedValue(runs)
    const wrapper = await opened()
    expect(views(wrapper)).toEqual([1, 0])

    desktop.value = false
    await flushPromises()

    expect(views(wrapper)).toEqual([0, 2])
  })

  it('load when opened and show the newest run as a log, its actions last and highlighted', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue(runs)
    const wrapper = await opened()

    expect(fetchMigrations).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-select]').attributes('data-selected')).toBe('b')
    expect(wrapper.get('[data-log-dialog-run]').text().replace(/\s+/g, ' ')).toBe('Run b')
    const lines = wrapper.findAll('[data-line]')
    expect(lines.map(line => line.findAll('td')[1]!.text())).toEqual(['INFO', 'CRITICAL'])
    expect(lines[0]!.text()).toContain('Kept [2] applications with their ids.')
    expect(lines[1]!.find('pre').text()).toBe(ACTION)
    expect(lines[1]!.findAll('td')[1]!.classes()).toContain('font-semibold')
  })

  it('list every run with its release, how it started and its outcome', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue(runs)
    const wrapper = await opened()

    const items = wrapper.findAll('[data-item]').map(item => item.text())
    expect(items[0]).toContain('Sage 0.3.0 · At start · Refused')
    expect(items[1]).toMatch(/Sage 0\.2\.0 · Platform restore$/)
    expect(wrapper.get('[data-indicator]').text()).toBe('refused')
  })

  it('show a run that was cut off as not finished', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue([
      migration('a', { outcome: 'unfinished', actions: 0 }),
    ])
    const wrapper = await opened()
    expect(wrapper.get('[data-item]').text()).toMatch(/Not finished$/)
    expect(wrapper.get('[data-indicator]').text()).toBe('not finished')
  })

  it('open on the run they are given, loading at once', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue(runs)
    const wrapper = mount(MigrationLogsButton, {
      props: { run: 'a' },
      global: { stubs },
    })
    await flushPromises()
    expect(fetchMigrations).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-select]').attributes('data-selected')).toBe('a')
  })

  it('open again on another run they are given, whether still open or closed', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue(runs)
    const wrapper = mount(MigrationLogsButton, { props: { run: 'a' }, global: { stubs } })
    await flushPromises()
    const dialog = wrapper.findComponent(LogDialog)

    await wrapper.setProps({ run: 'b' })
    await flushPromises()
    expect([
      dialog.props('open'),
      wrapper.get('[data-select]').attributes('data-selected'),
    ]).toEqual([true, 'b'])

    dialog.vm.$emit('update:open', false)
    await flushPromises()
    expect(dialog.props('open')).toBe(false)
    await wrapper.setProps({ run: 'a' })
    await flushPromises()
    expect([
      dialog.props('open'),
      wrapper.get('[data-select]').attributes('data-selected'),
    ]).toEqual([true, 'a'])
    expect(fetchMigrations).toHaveBeenCalledTimes(3)
  })

  it('open on the newest when the run they are given is not listed', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue(runs)
    const wrapper = mount(MigrationLogsButton, {
      props: { run: 'gone' },
      global: { stubs },
    })
    await flushPromises()
    expect(wrapper.find('[data-select]').attributes('data-selected')).toBe('b')
  })

  it('note above the log how many steps a run left to do by hand, and nothing for one that left none', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue([
      migration('b', { actions: 3 }),
      migration('a', { actions: 0 }),
    ])
    const wrapper = await opened()
    expect(wrapper.find('[data-actions-note]').text()).toBe(
      "This run left 3 steps to do manually, in the exact order shown. They're the lines marked CRITICAL at the end of the log."
    )

    vi.mocked(fetchMigrations).mockResolvedValue([migration('a', { actions: 0 })])
    const none = await opened()
    expect(none.find('[data-actions-note]').exists()).toBe(false)
  })

  it('say so when there is none', async () => {
    vi.mocked(fetchMigrations).mockResolvedValue([])
    const wrapper = await opened()
    expect(wrapper.find('[data-empty]').text()).toBe('No migrations yet.')
  })

  it('show a load that failed', async () => {
    vi.mocked(fetchMigrations).mockRejectedValue(new Error('Request failed'))
    const wrapper = await opened()
    expect(wrapper.find('[data-error]').text()).toBe('Request failed')
  })

  it('show the newest load when an earlier one answers last', async () => {
    let first!: (value: MigrationRun[]) => void
    vi.mocked(fetchMigrations)
      .mockImplementationOnce(() => new Promise(resolve => (first = resolve)))
      .mockResolvedValueOnce([runs[1]!])
    const wrapper = mount(MigrationLogsButton, { global: { stubs } })
    const button = wrapper.findAll('button').find(b => b.text().includes('Migration Logs'))!
    await button.trigger('click')
    await button.trigger('click')
    await flushPromises()
    first(runs)
    await flushPromises()

    expect(wrapper.findAll('[data-item]')).toHaveLength(1)
    expect(wrapper.find('[data-select]').attributes('data-selected')).toBe('a')
  })
})

import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import { watchFeed, watchState } from '@/lib/updates'
import { toLocalTime } from '@/lib/utils'
import Tasks from '@/pages/Tasks/index.vue'
import TaskTable from '@/pages/Tasks/TaskTable.vue'
import TaskCard from '@/pages/Tasks/TaskCard.vue'
import { createPinia, setActivePinia } from 'pinia'
import {
  fetchTaskHistory,
  fetchTaskHistoryFilters,
  fetchTasks,
  type FinishedTask,
  type QueueTask,
  type TaskHistoryPage,
} from '@/services/api'
import { desktop } from '../helpers/desktop'
import { followTopics } from '../helpers/topics'

vi.mock('@/composables/useDesktop', () => import('../helpers/desktop'))
vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))
const { route } = vi.hoisted(() => ({ route: { query: {} as Record<string, string> } }))
vi.mock('vue-router', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => route,
}))
vi.mock('vue-sonner', () => ({ toast: { error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchTaskHistory: vi.fn(),
  fetchTaskHistoryFilters: vi.fn(),
}))

const table = {
  props: ['rows', 'section'],
  template: '<div data-table>{{ rows.map(row => row.task_id).join(",") }}</div>',
}
const card = { props: ['task'], template: '<div data-card>{{ task.task_id }}</div>' }
const inline = { template: '<div><slot /></div>' }
const select = {
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div data-select><slot /></div>',
}
const option = { props: ['value'], template: '<div data-option>{{ value }}</div>' }
const stubs = {
  TaskTable: table,
  TaskCard: card,
  Select: select,
  SelectTrigger: inline,
  SelectValue: inline,
  SelectContent: inline,
  SelectItem: option,
}

const at = (minute: number) => `2026-01-01T12:${String(minute).padStart(2, '0')}:00`

function running(id: string): QueueTask {
  return {
    task_id: id,
    name: 'deploy',
    scopes: [],
    params: {},
    labels: {},
    executor: 'app',
    status: 'running',
    queued_at: at(0),
    started_at: at(1),
    quiet: false,
    dropped_by_restart: false,
    after: null,
  }
}

function finished(id: string, fields: Partial<FinishedTask> = {}): FinishedTask {
  return {
    task_id: id,
    name: 'deploy',
    scopes: ['app:demo-web'],
    params: {},
    labels: {},
    executor: 'app',
    status: 'completed',
    created_at: at(0),
    started_at: at(0),
    updated_at: at(10),
    finished_at: at(10),
    ...fields,
  }
}

const page = (tasks: FinishedTask[], total = tasks.length): TaskHistoryPage => ({ tasks, total })

// The page as the library has it once the first page of the history has loaded.
async function mountPage(first: TaskHistoryPage = page([])) {
  const topics = followTopics()
  vi.mocked(fetchTaskHistory).mockResolvedValueOnce(first)
  const wrapper = mount(Tasks, { global: { stubs } })
  const history = topics.topic('task-history')
  await history.load()
  await flushPromises()
  return { wrapper, topics, history }
}

type Page = Awaited<ReturnType<typeof mountPage>>['wrapper']

// The three tables, in the order of the page: running, queued, finished.
const tables = (wrapper: Page) => wrapper.findAll('[data-table]').map(found => found.text())
// The finished tasks' table, the last on the page.
const shown = (wrapper: Page) => tables(wrapper)[tables(wrapper).length - 1]
const emptyQueues = (wrapper: Page) =>
  wrapper.findAll('[data-queue-empty]').map(found => found.text())

const lastQuery = () => vi.mocked(fetchTaskHistory).mock.lastCall![0]

// The dropdowns, in the order of the page: status, name, executor.
async function choose(wrapper: Page, index: number, value: string) {
  wrapper.findAllComponents(select)[index]!.vm.$emit('update:modelValue', value)
  await flushPromises()
}

async function commit(wrapper: Page, id: string, value: string) {
  const field = wrapper.get(`#${id}`)
  await field.setValue(value)
  await field.trigger('change')
  await flushPromises()
}

beforeEach(() => {
  desktop.value = true
  route.query = {}
  vi.mocked(toast.error).mockReset()
  vi.mocked(fetchTaskHistory).mockReset()
  vi.mocked(fetchTaskHistory).mockResolvedValue(page([]))
  vi.mocked(fetchTaskHistoryFilters).mockResolvedValue({
    names: ['deploy', 'sync_workers'],
    executors: ['app', 'platform'],
    statuses: ['completed', 'failed', 'cancelled'],
  })
})

describe('what the page follows', () => {
  it('follows the queue and the finished tasks, whose load is the newest 100 of the history', async () => {
    const { topics } = await mountPage()

    expect(watchState).toHaveBeenCalledWith('tasks', fetchTasks, expect.anything())
    expect(watchFeed).toHaveBeenCalledWith('task-history', expect.any(Function), expect.anything())
    expect(topics.followed).toHaveLength(2)
    expect(lastQuery()).toEqual({
      name: '',
      executor: '',
      status: '',
      scope: '',
      label: '',
      from_ts: '',
      to_ts: '',
      limit: 100,
    })
  })

  it("starts with the filters of a notice's link, which can be changed", async () => {
    route.query = {
      status: 'interrupted',
      from: '2026-12-23T10:41Z',
      to: '2026-12-23T10:42Z',
    }
    const { wrapper } = await mountPage()

    expect(lastQuery()).toMatchObject({
      status: 'interrupted',
      from_ts: '2026-12-23T10:41:00.000Z',
      to_ts: '2026-12-23T10:42:00.000Z',
    })
    const from = wrapper.get<HTMLInputElement>('#task-from').element.value
    expect(from).toBe(toLocalTime(new Date('2026-12-23T10:41Z')))

    await commit(wrapper, 'task-from', '')
    expect(lastQuery()).toMatchObject({ status: 'interrupted', from_ts: '' })
  })

  it('leaves out a time in the link it cannot read', async () => {
    route.query = { from: 'yesterday' }
    await mountPage()

    expect(lastQuery()).toMatchObject({ from_ts: '' })
  })

  it('stops following both when it goes away', async () => {
    const { wrapper, topics } = await mountPage()

    wrapper.unmount()

    expect(topics.topic('tasks').stop).toHaveBeenCalledOnce()
    expect(topics.topic('task-history').stop).toHaveBeenCalledOnce()
  })
})

describe('loading', () => {
  it('shows a spinner until both have loaded', async () => {
    const topics = followTopics({ pending: true })
    const wrapper = mount(Tasks, { global: { stubs } })
    await flushPromises()
    expect(wrapper.text()).toContain('Loading tasks...')

    topics.topic('tasks').loaded()
    await flushPromises()
    expect(wrapper.text()).toContain('Loading tasks...')

    topics.topic('task-history').loaded()
    await flushPromises()
    expect(wrapper.text()).not.toContain('Loading tasks...')
  })

  it('says why the queue could not be loaded, in place of its lists, until a queue is pushed', async () => {
    const topics = followTopics({ pending: true })
    const wrapper = mount(Tasks, { global: { stubs } })
    topics.topic('tasks').failed(new Error('Manager unavailable'))
    topics.topic('task-history').loaded()
    await flushPromises()

    expect(wrapper.text()).not.toContain('Loading tasks...')
    expect(wrapper.get('[data-queue-error]').text()).toBe('Manager unavailable')
    expect(tables(wrapper)).toHaveLength(1)

    topics.topic('tasks').push({ running: [], queued: [] })
    await flushPromises()

    expect(wrapper.find('[data-queue-error]').exists()).toBe(false)
    expect(emptyQueues(wrapper)).toEqual(['No running tasks', 'No queued tasks'])
  })

  it('says why the finished tasks could not be loaded, in place of their list, keeping the filters', async () => {
    const topics = followTopics({ pending: true })
    const wrapper = mount(Tasks, { global: { stubs } })
    topics.topic('tasks').loaded()
    topics.topic('task-history').failed(new Error('History unavailable'))
    await flushPromises()

    expect(wrapper.text()).not.toContain('Loading tasks...')
    expect(wrapper.get('[data-finished-error]').text()).toBe('History unavailable')
    expect(wrapper.text()).not.toContain('No finished tasks')
    expect(tables(wrapper)).toHaveLength(0)
    expect(emptyQueues(wrapper)).toEqual(['No running tasks', 'No queued tasks'])
    expect(wrapper.find('#task-scope').exists()).toBe(true)
  })

  it('offers the statuses, names and executors stored, after a choice of any', async () => {
    const { wrapper } = await mountPage()

    const options = wrapper
      .findAll('[data-select]')
      .map(found => found.findAll('[data-option]').map(each => each.text()))

    expect(options).toEqual([
      ['any', 'completed', 'failed', 'cancelled'],
      ['any', 'deploy', 'sync_workers'],
      ['any', 'app', 'platform'],
    ])
  })
})

describe('the queue', () => {
  it('and the finished tasks render as tables on a wide window and only as cards on a narrow one', async () => {
    const { wrapper, topics } = await mountPage(page([finished('f1')]))
    topics.topic('tasks').push({ running: [running('a')], queued: [running('b'), running('c')] })
    await flushPromises()
    const cards = () => wrapper.findAll('[data-card]').map(found => found.text())
    expect([tables(wrapper), cards()]).toEqual([['a', 'b,c', 'f1'], []])

    desktop.value = false
    await flushPromises()

    expect([tables(wrapper), cards()]).toEqual([[], ['a', 'b', 'c', 'f1']])
  })

  it('shows the running and the queued tasks as they are', async () => {
    const { wrapper, topics } = await mountPage()

    topics.topic('tasks').push({ running: [running('a')], queued: [running('b'), running('c')] })
    await flushPromises()

    expect(tables(wrapper).slice(0, 2)).toEqual(['a', 'b,c'])
    expect(wrapper.text()).toContain('Running (1)')
    expect(wrapper.text()).toContain('Queued (2)')
  })

  it('shows what the queue holds now, not what it held before', async () => {
    const { wrapper, topics } = await mountPage()
    topics.topic('tasks').push({ running: [running('a')], queued: [] })

    topics.topic('tasks').push({ running: [], queued: [running('b')] })
    await flushPromises()

    expect(emptyQueues(wrapper)).toEqual(['No running tasks'])
    expect(tables(wrapper).slice(0, 1)).toEqual(['b'])
  })

  it('leaves out the quiet tasks, running or queued, from the lists and their counts', async () => {
    const { wrapper, topics } = await mountPage()
    const quiet = (id: string) => ({ ...running(id), quiet: true })

    topics
      .topic('tasks')
      .push({ running: [quiet('a'), running('b')], queued: [running('c'), quiet('d')] })
    await flushPromises()

    expect(tables(wrapper).slice(0, 2)).toEqual(['b', 'c'])
    expect(wrapper.text()).toContain('Running (1)')
    expect(wrapper.text()).toContain('Queued (1)')
  })
})

describe('the finished tasks', () => {
  it('show the newest and how many match, and say when they are not all', async () => {
    const { wrapper } = await mountPage(page([finished('t2'), finished('t1')], 312))

    expect(shown(wrapper)).toBe('t2,t1')
    expect(wrapper.text()).toContain('Finished (312)')
    expect(wrapper.text()).toContain('Showing the latest 2 of 312.')
  })

  it('say nothing more when all that match are shown', async () => {
    const { wrapper } = await mountPage(page([finished('t2'), finished('t1')]))

    expect(wrapper.text()).toContain('Finished (2)')
    expect(wrapper.text()).not.toContain('Showing the latest')
  })

  it('are loaded again with each filter chosen or committed', async () => {
    const { wrapper } = await mountPage(page([], 120))

    await choose(wrapper, 1, 'deploy')
    expect(lastQuery()).toMatchObject({ name: 'deploy', limit: 100 })
    await choose(wrapper, 0, 'failed')
    await choose(wrapper, 2, 'platform')
    await commit(wrapper, 'task-scope', ' app:demo-web ')
    await commit(wrapper, 'task-label', ' web ')
    await commit(wrapper, 'task-from', '2026-01-01T12:00')
    await commit(wrapper, 'task-to', '2026-01-01T13:30')

    expect(lastQuery()).toEqual({
      name: 'deploy',
      executor: 'platform',
      status: 'failed',
      scope: 'app:demo-web',
      label: 'web',
      from_ts: '2026-01-01T12:00:00.000Z',
      to_ts: '2026-01-01T13:30:00.000Z',
      limit: 100,
    })
  })

  it('show what was asked last, whichever answer comes first', async () => {
    const { wrapper } = await mountPage()
    let answerFirst!: (value: TaskHistoryPage) => void
    vi.mocked(fetchTaskHistory)
      .mockImplementationOnce(() => new Promise(resolve => (answerFirst = resolve)))
      .mockResolvedValueOnce(page([finished('newer')]))

    await choose(wrapper, 1, 'deploy')
    await choose(wrapper, 1, 'sync_workers')
    answerFirst(page([finished('older')]))
    await flushPromises()

    expect(shown(wrapper)).toBe('newer')
  })
})

describe('what the manager pushes', () => {
  it('is added newest finished first and counted, each task once', async () => {
    const { wrapper, history } = await mountPage(page([finished('t2', { finished_at: at(20) })], 1))

    history.push([finished('t1', { finished_at: at(10) }), finished('t3', { finished_at: at(30) })])
    history.push([finished('t3', { finished_at: at(30) })])
    await flushPromises()

    expect(shown(wrapper)).toBe('t3,t2,t1')
    expect(wrapper.text()).toContain('Finished (3)')
  })

  it('grows the list up to the newest 1000', async () => {
    const second = (index: number) =>
      `2026-01-01T12:${String(Math.floor(index / 60)).padStart(2, '0')}:${String(index % 60).padStart(2, '0')}`
    const tasks = Array.from({ length: 1000 }, (_, index) =>
      finished(`t${String(index).padStart(4, '0')}`, { finished_at: second(index) })
    ).reverse()
    const { wrapper, history } = await mountPage(page(tasks, 1030))

    history.push([finished('newest', { finished_at: second(1000) })])
    await flushPromises()

    const ids = shown(wrapper)!.split(',')
    expect(ids).toHaveLength(1000)
    expect([ids[0], ids[999]]).toEqual(['newest', 't0001'])
    expect(wrapper.text()).toContain('Finished (1031)')
  })

  it.each([
    ['another name', { name: 'sync_workers' }],
    ['another executor', { executor: 'platform' }],
    ['another status', { status: 'failed' }],
    ['a sibling scope', { scopes: ['app:demo-web2'] }],
    ['a parent scope', { scopes: ['app'] }],
    ['finished before the window', { finished_at: '2026-01-01T11:59:59' }],
    ['queued after the window', { created_at: '2026-01-01T13:30:01' }],
  ])('is left out when it has %s', async (_case, fields) => {
    const { wrapper, history } = await mountPage()
    await choose(wrapper, 1, 'deploy')
    await choose(wrapper, 0, 'completed')
    await choose(wrapper, 2, 'app')
    await commit(wrapper, 'task-scope', 'app:demo-web')
    await commit(wrapper, 'task-from', '2026-01-01T12:00')
    await commit(wrapper, 'task-to', '2026-01-01T13:30')

    history.push([finished('in'), finished('out', fields)])
    await flushPromises()

    expect(shown(wrapper)).toBe('in')
  })

  it('is let through by a scope that is its parent, and by a window it was active in', async () => {
    const { wrapper, history } = await mountPage()
    await commit(wrapper, 'task-scope', 'app')
    await commit(wrapper, 'task-from', '2026-01-01T12:05')
    await commit(wrapper, 'task-to', '2026-01-01T12:05')

    history.push([finished('across', { scopes: ['platform', 'app:demo-web'] })])
    await flushPromises()

    expect(shown(wrapper)).toBe('across')
  })

  it.each([
    ['app:demo*', ['app:demo-web'], ['app:other']],
    ['*WEB', ['app:demo-web'], ['app:demo-web2']],
    ['app:demo.web', ['app:demo.web'], ['app:demo-web']],
  ])(
    'with the scope %s, is let through by %j and left out by %j',
    async (scope, inScopes, outScopes) => {
      const { wrapper, history } = await mountPage()
      await commit(wrapper, 'task-scope', scope)

      history.push([finished('in', { scopes: inScopes }), finished('out', { scopes: outScopes })])
      await flushPromises()

      expect(shown(wrapper)).toBe('in')
    }
  )

  it('is let through when it finished as the window opens, or was queued as it closes', async () => {
    const { wrapper, history } = await mountPage()
    await commit(wrapper, 'task-from', '2026-01-01T12:00')
    await commit(wrapper, 'task-to', '2026-01-01T13:30')

    history.push([
      finished('opens', { created_at: '2026-01-01T11:00:00', finished_at: '2026-01-01T12:00:00' }),
      finished('closes', { created_at: '2026-01-01T13:30:00', finished_at: '2026-01-01T14:00:00' }),
    ])
    await flushPromises()

    expect(shown(wrapper)).toBe('closes,opens')
  })

  it('is kept when it arrives while the list loads', async () => {
    const { wrapper, history } = await mountPage()
    let answer!: (value: TaskHistoryPage) => void
    vi.mocked(fetchTaskHistory).mockImplementationOnce(
      () => new Promise(resolve => (answer = resolve))
    )

    await choose(wrapper, 1, 'deploy')
    history.push([finished('pushed', { finished_at: at(30) })])
    answer(page([finished('loaded', { finished_at: at(20) })], 1))
    await flushPromises()

    expect(shown(wrapper)).toBe('pushed,loaded')
    expect(wrapper.text()).toContain('Finished (2)')
  })

  it('is merged with the newest loaded again when the socket connects again', async () => {
    const { wrapper, history } = await mountPage(page([finished('t2', { finished_at: at(20) })], 5))
    history.push([finished('t3', { finished_at: at(30) })])
    await flushPromises()

    vi.mocked(fetchTaskHistory).mockResolvedValueOnce(
      page([finished('t4', { finished_at: at(40) }), finished('t3', { finished_at: at(30) })], 7)
    )
    await history.load()
    await flushPromises()

    expect(fetchTaskHistory).toHaveBeenCalledTimes(2)
    expect(shown(wrapper)).toBe('t4,t3,t2')
    expect(wrapper.text()).toContain('Finished (7)')
  })
})

describe('resource labels', () => {
  it('filters pushed tasks by a literal substring of any label value', async () => {
    const { wrapper, history } = await mountPage()
    await commit(wrapper, 'task-label', 'WEB_100%')
    history.push([
      finished('in', { labels: { Application: 'shop / web_100%' } }),
      finished('out', { labels: { Application: 'shop / web' } }),
      finished('key', { labels: { WEB_100: 'api' } }),
    ])
    await flushPromises()
    expect(shown(wrapper)).toBe('in')
    expect(wrapper.text()).toContain('Finished (1)')
  })

  it.each([TaskTable, TaskCard])('shows resource names with their values', component => {
    setActivePinia(createPinia())
    const task = finished('labelled', { labels: { Application: 'Shop / Web', Worker: 'w1' } })
    const wrapper = mount(component as typeof TaskCard, {
      props: { task, rows: [task], section: 'finished' },
      global: { stubs: { TaskLogsButton: true } },
    })
    expect(wrapper.text()).toContain('Application')
    expect(wrapper.text()).toContain('Shop / Web')
    expect(wrapper.text()).toContain('Worker')
    expect(wrapper.text()).toContain('w1')
  })
})

import { defineComponent, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { useFeedList, type FeedListOptions } from '@/composables/useFeedList'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))

function mountList<Row, Query = void>(options: FeedListOptions<Row, Query>) {
  let list!: ReturnType<typeof useFeedList<Row, Query>>
  const Host = defineComponent({
    setup() {
      list = useFeedList(options)
      return () => null
    },
  })
  return { wrapper: mount(Host), list }
}

describe('useFeedList', () => {
  it('re-subscribes and resets rows when the reactive topic changes', async () => {
    const topics = followTopics()
    const app = ref('app-1')
    const load = vi.fn(async () => ({
      rows: [{ id: app.value === 'app-1' ? 1 : 2, text: app.value }],
    }))

    const { wrapper, list } = mountList<{ id: number; text: string }>({
      topic: () => `application-logs:p-${app.value}`,
      order: (a, b) => a.id - b.id,
      newestFirst: false,
      key: row => row.id,
      load,
    })

    const first = topics.topic('application-logs:p-app-1')
    await first.load()
    await flushPromises()
    expect(list.rows.value).toEqual([{ id: 1, text: 'app-1' }])

    app.value = 'app-2'
    await flushPromises()

    expect(first.stop).toHaveBeenCalledOnce()
    const second = topics.topic('application-logs:p-app-2')
    expect(list.rows.value).toEqual([])
    await second.load()
    await flushPromises()
    expect(list.rows.value).toEqual([{ id: 2, text: 'app-2' }])

    wrapper.unmount()
    expect(second.stop).toHaveBeenCalledOnce()
  })

  it('follows nothing while its topic is null, and drops its rows when it becomes null', async () => {
    const topics = followTopics()
    const topic = ref<string | null>(null)
    const { list } = mountList<{ id: number }>({
      topic: () => topic.value,
      order: (a, b) => a.id - b.id,
      newestFirst: false,
      key: row => row.id,
      load: vi.fn(async () => ({ rows: [] })),
    })
    await flushPromises()
    expect([topics.followed.length, list.loading.value]).toEqual([0, false])

    topic.value = 'task-logs:t1'
    await flushPromises()
    topics.topic('task-logs:t1').push([{ id: 1 }])
    expect(list.rows.value).toEqual([{ id: 1 }])

    topic.value = null
    await flushPromises()
    expect(topics.topic('task-logs:t1').stop).toHaveBeenCalledOnce()
    expect([list.rows.value, list.loading.value]).toEqual([[], false])
  })

  it('loads the newest again, not after a pushed row, until a load has answered', async () => {
    const topics = followTopics({ pending: true })
    const load = vi.fn(async (_query: void, _newest: { id: number } | undefined) => ({
      rows: [{ id: 1 }],
    }))
    mountList<{ id: number }>({
      topic: 'task-logs:t1',
      order: (a, b) => a.id - b.id,
      newestFirst: false,
      key: row => row.id,
      load,
    })
    const feed = topics.topic('task-logs:t1')
    feed.push([{ id: 50 }])
    feed.failed(new Error('Network error'))
    await flushPromises()

    await feed.load()
    await feed.load()
    expect(load.mock.calls.map(([, newest]) => newest)).toEqual([undefined, { id: 50 }])
  })

  it('loads nothing for new filters while its topic is null', async () => {
    followTopics()
    const level = ref('all')
    const load = vi.fn(async () => ({ rows: [] }))
    mountList<{ id: number }, string>({
      topic: () => null,
      order: (a, b) => a.id - b.id,
      newestFirst: false,
      key: row => row.id,
      query: () => level.value,
      load,
    })
    level.value = 'error'
    await flushPromises()
    expect(load).not.toHaveBeenCalled()
  })

  it('clears the error of a load for new filters once a later load for them answers', async () => {
    const topics = followTopics({ pending: true })
    const level = ref('all')
    const load = vi
      .fn()
      .mockRejectedValueOnce(new Error('Network error'))
      .mockResolvedValue({ rows: [{ id: 1 }] })
    const { list } = mountList<{ id: number }, string>({
      topic: 'tasks',
      order: (a, b) => a.id - b.id,
      newestFirst: false,
      key: row => row.id,
      load,
      query: () => level.value,
    })
    await flushPromises()

    level.value = 'errors'
    await flushPromises()
    expect(list.error.value).toBe('Network error')

    const feed = topics.topic('tasks')
    await feed.load()
    feed.loaded()
    await flushPromises()

    expect([list.rows.value, list.error.value, list.loading.value]).toEqual([
      [{ id: 1 }],
      '',
      false,
    ])
  })

  it('adds pushed rows that come after the newest at that end, and others in order, each once', async () => {
    const topics = followTopics()
    const { list } = mountList<{ id: number }>({
      topic: 'task-logs:t1',
      order: (a, b) => a.id - b.id,
      newestFirst: false,
      key: row => row.id,
      load: vi.fn(async () => ({ rows: [{ id: 1 }, { id: 2 }] })),
      ceiling: 4,
    })
    const feed = topics.topic('task-logs:t1')
    await feed.load()
    await flushPromises()

    feed.push([{ id: 4 }, { id: 3 }])
    expect(list.rows.value.map(row => row.id)).toEqual([1, 2, 3, 4])
    feed.push([{ id: 2 }, { id: 0 }])
    expect([list.rows.value.map(row => row.id), list.more.value]).toEqual([[1, 2, 3, 4], true])
    feed.push([{ id: 4 }, { id: 5 }])
    expect(list.rows.value.map(row => row.id)).toEqual([2, 3, 4, 5])
  })

  it('keeps a pushed row that sorts level with the newest held, newest first', async () => {
    const topics = followTopics()
    const { list } = mountList<{ key: string; at: number }>({
      topic: 'task-history',
      order: (a, b) => b.at - a.at,
      newestFirst: true,
      key: row => row.key,
      load: vi.fn(async () => ({ rows: [{ key: 'a', at: 2 }] })),
      ceiling: 3,
    })
    const feed = topics.topic('task-history')
    await feed.load()
    await flushPromises()

    feed.push([{ key: 'b', at: 2 }])
    expect(list.rows.value.map(row => row.key)).toEqual(['a', 'b'])
    feed.push([{ key: 'c', at: 3 }])
    feed.push([{ key: 'd', at: 4 }])
    expect([list.rows.value.map(row => row.key), list.more.value]).toEqual([['d', 'c', 'a'], true])
  })

  it('ignores a late failure from an earlier load after a reconnect load already succeeded', async () => {
    const topics = followTopics({ pending: true })
    const level = ref('all')
    const pending: Array<{
      resolve: (page: { rows: Array<{ id: number }>; total?: number }) => void
      reject: (err: unknown) => void
    }> = []
    const load = vi.fn(
      () =>
        new Promise<{ rows: Array<{ id: number }>; total?: number }>((resolve, reject) => {
          pending.push({ resolve, reject })
        })
    )
    const { list } = mountList<{ id: number }, string>({
      topic: 'tasks',
      order: (a, b) => a.id - b.id,
      newestFirst: false,
      key: row => row.id,
      load,
      query: () => level.value,
    })
    const feed = topics.topic('tasks')

    // Trigger filter-change load A, then overlap reconnect load B for the same generation.
    level.value = 'errors'
    await flushPromises()
    const reconnect = feed.load()
    expect(pending).toHaveLength(2)

    // Reconnect load B succeeds first; earlier load A fails afterward.
    pending[1]!.resolve({ rows: [{ id: 1 }, { id: 2 }], total: 2 })
    await reconnect
    pending[0]!.reject(new Error('stale network failure'))
    await flushPromises()

    expect(list.rows.value).toEqual([{ id: 1 }, { id: 2 }])
    expect(list.total.value).toBe(2)
    expect(list.error.value).toBe('')
    expect(list.loading.value).toBe(false)
  })

  it('keeps the newer total when an older overlapping load finishes later', async () => {
    const topics = followTopics({ pending: true })
    const pending: Array<{
      resolve: (page: { rows: Array<{ id: number }>; total: number }) => void
      reject: (err: unknown) => void
    }> = []
    const load = vi.fn(
      () =>
        new Promise<{ rows: Array<{ id: number }>; total: number }>((resolve, reject) => {
          pending.push({ resolve, reject })
        })
    )
    const { list } = mountList<{ id: number }>({
      topic: 'task-history',
      order: (a, b) => b.id - a.id,
      newestFirst: true,
      key: row => row.id,
      load,
    })
    const feed = topics.topic('task-history')

    const first = feed.load()
    const second = feed.load()

    pending[1]!.resolve({ rows: [{ id: 3 }, { id: 2 }], total: 12 })
    await second
    feed.push([{ id: 4 }])
    expect(list.total.value).toBe(13)

    pending[0]!.resolve({ rows: [{ id: 2 }, { id: 1 }], total: 10 })
    await first

    expect(list.rows.value.map(row => row.id)).toEqual([4, 3, 2, 1])
    expect(list.total.value).toBe(13)
  })

  it('counts pushes that arrive while two loads overlap even if the newer load fails', async () => {
    const topics = followTopics({ pending: true })
    const pending: Array<{
      resolve: (page: { rows: Array<{ id: number }>; total: number }) => void
      reject: (err: unknown) => void
    }> = []
    const load = vi.fn(
      () =>
        new Promise<{ rows: Array<{ id: number }>; total: number }>((resolve, reject) => {
          pending.push({ resolve, reject })
        })
    )
    const { list } = mountList<{ id: number }>({
      topic: 'task-history',
      order: (a, b) => b.id - a.id,
      newestFirst: true,
      key: row => row.id,
      load,
    })
    const feed = topics.topic('task-history')

    const first = feed.load()
    const second = feed.load()

    // Push arrives while both loads are in flight; newer load fails, older load succeeds.
    feed.push([{ id: 99 }])
    pending[1]!.reject(new Error('transient'))
    await second.catch(() => {})

    pending[0]!.resolve({ rows: [{ id: 2 }, { id: 1 }], total: 10 })
    await first

    expect(list.rows.value.map(row => row.id)).toEqual([99, 2, 1])
    expect(list.total.value).toBe(11)
  })
})

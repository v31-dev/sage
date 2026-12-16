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
})

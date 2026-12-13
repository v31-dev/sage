import { defineComponent, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { useFeedList } from '@/composables/useFeedList'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))

describe('useFeedList', () => {
  it('re-subscribes and resets rows when the reactive topic changes', async () => {
    const topics = followTopics()
    const app = ref('app-1')
    const load = vi.fn(async () => ({
      rows: [{ id: app.value === 'app-1' ? 1 : 2, text: app.value }],
    }))

    let list!: ReturnType<typeof useFeedList<{ id: number; text: string }>>
    const Host = defineComponent({
      setup() {
        list = useFeedList({
          topic: () => `application-logs:p-${app.value}`,
          order: (a, b) => a.id - b.id,
          newestFirst: false,
          key: row => row.id,
          load,
        })
        return () => null
      },
    })
    const wrapper = mount(Host)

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
})

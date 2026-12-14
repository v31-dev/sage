import { defineComponent, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { useWatchedState } from '@/composables/useWatchedState'
import { followTopics } from '../helpers/topics'

vi.mock('@/lib/updates', () => ({ watchState: vi.fn(), watchFeed: vi.fn() }))

function mountWatched<T>(setupFn: () => ReturnType<typeof useWatchedState<T>>): {
  wrapper: ReturnType<typeof mount>
  state: ReturnType<typeof useWatchedState<T>>
} {
  let state!: ReturnType<typeof useWatchedState<T>>
  const Host = defineComponent({
    setup() {
      state = setupFn()
      return () => null
    },
  })
  const wrapper = mount(Host)
  return { wrapper, state }
}

describe('useWatchedState', () => {
  it('loads initial state, accepts pushes, and delegates refresh to watchState', async () => {
    const topics = followTopics({ pending: true })
    const load = vi.fn().mockResolvedValue({ count: 2 })
    const { state, wrapper } = mountWatched(() =>
      useWatchedState<{ count: number }>({ topic: 'application:p/a', load })
    )

    expect(state.loading.value).toBe(true)
    const entry = topics.topic('application:p/a')
    entry.push({ count: 1 })
    entry.loaded()
    await flushPromises()

    expect(state.loading.value).toBe(false)
    expect(state.data.value).toEqual({ count: 1 })

    await state.refresh()
    expect(entry.refresh).toHaveBeenCalledOnce()
    expect(state.data.value).toEqual({ count: 2 })

    wrapper.unmount()
    expect(entry.stop).toHaveBeenCalledOnce()
  })

  it('sets notFound on 404 initial load or pushed gone when trackNotFound is enabled', async () => {
    const topics = followTopics({ pending: true })
    const onNotFound = vi.fn()
    const { state } = mountWatched(() =>
      useWatchedState<string>({
        topic: 'worker:w1',
        load: vi.fn(),
        trackNotFound: true,
        onNotFound,
      })
    )

    topics.topic('worker:w1').failed(Object.assign(new Error('Missing'), { status: 404 }))
    await flushPromises()

    expect(state.loading.value).toBe(false)
    expect(state.notFound.value).toBe(true)
    expect(state.error.value).toBe('')
    expect(onNotFound).toHaveBeenCalledOnce()
  })

  it('sets error on non-404 initial load failure and calls onError', async () => {
    const topics = followTopics({ pending: true })
    const onError = vi.fn()
    const { state } = mountWatched(() =>
      useWatchedState<string>({
        topic: 'domains',
        load: vi.fn(),
        errorMessage: 'Fallback error',
        onError,
      })
    )

    topics.topic('domains').failed(new Error('Network down'))
    await flushPromises()

    expect(state.loading.value).toBe(false)
    expect(state.error.value).toBe('Network down')
    expect(onError).toHaveBeenCalledOnce()
  })

  it('re-subscribes when the reactive topic changes and ignores stale errors from the old topic', async () => {
    const topics = followTopics({ pending: true })
    const name = ref('a1')
    const { state } = mountWatched(() =>
      useWatchedState<string>({
        topic: () => `application:p/${name.value}`,
        load: vi.fn(),
      })
    )

    const first = topics.topic('application:p/a1')
    name.value = 'a2'
    await flushPromises()

    expect(first.stop).toHaveBeenCalledOnce()
    const second = topics.topic('application:p/a2')

    // Reject the old topic's first load after switching — must not poison the new topic.
    first.failed(new Error('stale error'))
    second.push('app-2')
    second.loaded()
    await flushPromises()

    expect(state.error.value).toBe('')
    expect(state.loading.value).toBe(false)
    expect(state.data.value).toBe('app-2')
  })
  it('follows nothing while the topic is null, and starts and stops as it is set and cleared', async () => {
    const topics = followTopics({ pending: true })
    const name = ref<string | null>(null)
    const { state } = mountWatched(() =>
      useWatchedState<string>({
        topic: () => (name.value ? `volume-backups:${name.value}` : null),
        load: vi.fn(),
      })
    )
    await flushPromises()
    expect([topics.followed.length, state.loading.value, state.data.value]).toEqual([
      0,
      false,
      null,
    ])

    name.value = 'v1'
    await flushPromises()
    const followed = topics.topic('volume-backups:v1')
    expect(state.loading.value).toBe(true)
    followed.push('backups')
    followed.loaded()
    await flushPromises()
    expect([state.loading.value, state.data.value]).toEqual([false, 'backups'])

    name.value = null
    await flushPromises()
    expect(followed.stop).toHaveBeenCalledOnce()
    expect([state.loading.value, state.data.value]).toEqual([false, null])
    await state.refresh()
    expect(followed.refresh).not.toHaveBeenCalled()
  })

  it('clears an error from the first load when a state is pushed', async () => {
    const topics = followTopics({ pending: true })
    const { state } = mountWatched(() =>
      useWatchedState<string>({ topic: 'release', load: vi.fn() })
    )
    const followed = topics.topic('release')
    followed.failed(new Error('down'))
    await flushPromises()
    expect(state.error.value).toBe('down')

    followed.push('v2')
    await flushPromises()

    expect([state.error.value, state.data.value]).toEqual(['', 'v2'])
  })
})

import { defineComponent, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { usePolling } from '@/composables/usePolling'

function mountPolling<T>(setupFn: () => ReturnType<typeof usePolling<T>>): {
  wrapper: ReturnType<typeof mount>
  state: ReturnType<typeof usePolling<T>>
} {
  let state!: ReturnType<typeof usePolling<T>>
  const Host = defineComponent({
    setup() {
      state = setupFn()
      return () => null
    },
  })
  const wrapper = mount(Host)
  return { wrapper, state }
}

describe('usePolling', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('schedules the next poll only after the current request settles and keeps data visible', async () => {
    const resolvers: Array<(v: number) => void> = []
    const load = vi.fn(() => new Promise<number>(resolve => resolvers.push(resolve)))
    const { state, wrapper } = mountPolling(() => usePolling({ load, intervalMs: 1000 }))

    expect(load).toHaveBeenCalledTimes(1)
    expect(state.loading.value).toBe(true)

    // Advancing past interval while first request is still pending must not start a second request.
    await vi.advanceTimersByTimeAsync(5000)
    expect(load).toHaveBeenCalledTimes(1)

    resolvers[0]!(10)
    await flushPromises()
    expect(state.loading.value).toBe(false)
    expect(state.data.value).toBe(10)

    await vi.advanceTimersByTimeAsync(1000)
    expect(load).toHaveBeenCalledTimes(2)
    // Background poll keeps existing data visible without flipping loading back on.
    expect(state.loading.value).toBe(false)
    expect(state.data.value).toBe(10)

    resolvers[1]!(20)
    await flushPromises()
    expect(state.data.value).toBe(20)

    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(5000)
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('drops stale responses and errors when reactive deps change', async () => {
    const period = ref('1h')
    const pending: Array<{ resolve: (v: string) => void; reject: (e: unknown) => void }> = []
    const load = vi.fn(
      () =>
        new Promise<string>((resolve, reject) => {
          pending.push({ resolve, reject })
        })
    )
    const { state } = mountPolling(() => usePolling({ load, intervalMs: 1000, deps: period }))

    period.value = '24h'
    await flushPromises()
    expect(load).toHaveBeenCalledTimes(2)
    expect(state.loading.value).toBe(true)

    // Older 1h request rejects after 24h has started — must be ignored.
    pending[0]!.reject(new Error('old error'))
    await flushPromises()
    expect(state.error.value).toBe('')
    expect(state.loading.value).toBe(true)

    // Newer 24h request resolves.
    pending[1]!.resolve('24h-data')
    await flushPromises()
    expect(state.loading.value).toBe(false)
    expect(state.data.value).toBe('24h-data')
  })

  it('clears old data when deps change and the new load fails, but keeps data on same-key refresh errors', async () => {
    const period = ref('1h')
    const load = vi
      .fn<() => Promise<string>>()
      .mockResolvedValueOnce('1h-data')
      .mockRejectedValueOnce(new Error('transient'))
      .mockRejectedValueOnce(new Error('24h failed'))
    const { state } = mountPolling(() => usePolling({ load, intervalMs: 1000, deps: period }))
    await flushPromises()
    expect(state.data.value).toBe('1h-data')

    // Same-key background poll failure keeps existing data.
    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()
    expect(state.data.value).toBe('1h-data')
    expect(state.error.value).toBe('transient')

    // Switching deps clears old data so a failure never displays stale samples under the new selection.
    period.value = '24h'
    await flushPromises()
    expect(state.data.value).toBeNull()
    expect(state.error.value).toBe('24h failed')
  })

  it('ignores late responses after unmount', async () => {
    let resolveLoad!: (v: string) => void
    const load = vi.fn(() => new Promise<string>(resolve => (resolveLoad = resolve)))
    const { state, wrapper } = mountPolling(() => usePolling({ load, intervalMs: 1000 }))

    wrapper.unmount()
    resolveLoad('late')
    await flushPromises()

    expect(state.data.value).toBeNull()
  })
})

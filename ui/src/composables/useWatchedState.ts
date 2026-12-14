import { onMounted, onUnmounted, ref, toValue, watch, type MaybeRefOrGetter, type Ref } from 'vue'
import type { APIError } from '@/lib/api'
import { watchState, type WatchHandle } from '@/lib/updates'

export interface WatchedStateOptions<T> {
  // Null follows nothing: no data, not loading.
  topic: MaybeRefOrGetter<string | null>
  load: () => Promise<T>
  trackNotFound?: boolean
  errorMessage?: string
  onState?: (next: T, firstLoad: boolean) => void
  onNotFound?: () => void
  onError?: (err: unknown) => void
}

/**
 * Follows a state topic across a component's lifetime and reactive topic changes: exposes loading, error,
 * not-found, and an ordered `refresh()` handle owned by `watchState`.
 */
export function useWatchedState<T>(options: WatchedStateOptions<T>) {
  const data = ref<T | null>(null) as Ref<T | null>
  const loading = ref(toValue(options.topic) !== null)
  const error = ref('')
  const notFound = ref(false)

  let handle: WatchHandle | undefined
  let generation = 0
  let mounted = false

  function handleState(next: T) {
    const firstLoad = data.value === null
    error.value = ''
    notFound.value = false
    data.value = next
    options.onState?.(next, firstLoad)
  }

  function handleNotFound() {
    data.value = null
    error.value = ''
    notFound.value = true
    options.onNotFound?.()
  }

  async function subscribe(topic: string | null) {
    handle?.stop()
    handle = undefined
    const current = ++generation
    data.value = null
    error.value = ''
    notFound.value = false
    loading.value = topic !== null
    if (topic === null) return

    const next = options.trackNotFound
      ? watchState(topic, options.load, handleState, handleNotFound)
      : watchState(topic, options.load, handleState)
    handle = next

    try {
      await next.first
    } catch (err) {
      if (!mounted || current !== generation) return
      const status = (err as APIError | null)?.status
      if (options.trackNotFound && status === 404) {
        handleNotFound()
      } else {
        error.value =
          err instanceof Error ? err.message : (options.errorMessage ?? 'Failed to load')
        options.onError?.(err)
      }
    } finally {
      if (mounted && current === generation) {
        loading.value = false
      }
    }
  }

  function refresh() {
    return handle ? handle.refresh() : Promise.resolve()
  }

  watch(
    () => toValue(options.topic),
    nextTopic => {
      if (mounted) void subscribe(nextTopic)
    }
  )

  onMounted(() => {
    mounted = true
    void subscribe(toValue(options.topic))
  })

  onUnmounted(() => {
    mounted = false
    handle?.stop()
    handle = undefined
  })

  return { data, loading, error, notFound, refresh }
}

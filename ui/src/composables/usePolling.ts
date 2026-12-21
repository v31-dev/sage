import { onMounted, onUnmounted, ref, watch, type Ref, type WatchSource } from 'vue'

export interface PollingOptions<T> {
  load: () => Promise<T>
  intervalMs: number
  deps?: WatchSource | WatchSource[]
  errorMessage?: string
}

/**
 * Single-chain periodic loader: schedules the next poll only after the current request settles, drops stale
 * responses when reactive `deps` change, and keeps existing data visible during background refreshes.
 */
export function usePolling<T>(options: PollingOptions<T>) {
  const data = ref<T | null>(null) as Ref<T | null>
  const loading = ref(true)
  const error = ref('')

  let generation = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let disposed = false

  async function run(showLoading: boolean) {
    clearTimeout(timer)
    timer = undefined
    const current = ++generation
    if (showLoading) {
      data.value = null
      loading.value = true
      error.value = ''
    }
    try {
      const next = await options.load()
      if (disposed || current !== generation) return
      error.value = ''
      data.value = next
    } catch (err) {
      if (disposed || current !== generation) return
      error.value = err instanceof Error ? err.message : (options.errorMessage ?? 'Failed to load')
    } finally {
      if (!disposed && current === generation) {
        loading.value = false
        timer = setTimeout(() => {
          void run(false)
        }, options.intervalMs)
      }
    }
  }

  if (options.deps) {
    watch(options.deps, () => {
      if (!disposed) void run(true)
    })
  }

  onMounted(() => {
    void run(true)
  })

  onUnmounted(() => {
    disposed = true
    clearTimeout(timer)
    timer = undefined
  })

  return {
    data,
    loading,
    error,
    refresh: () => run(false),
  }
}

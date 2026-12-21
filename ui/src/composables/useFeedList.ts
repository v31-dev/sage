import {
  onMounted,
  onUnmounted,
  ref,
  shallowRef,
  toValue,
  watch,
  type MaybeRefOrGetter,
  type Ref,
} from 'vue'
import { watchFeed } from '@/lib/updates'

// What a list's route answers a load with: its rows, whether it had more than it sent, and how many match in all.
export interface FeedPage<Row> {
  rows: Row[]
  more?: boolean
  total?: number
}

export interface FeedListOptions<Row, Query> {
  // Null follows nothing: no rows, not loading.
  topic: MaybeRefOrGetter<string | null>
  // The order the rows are shown in, and whether it starts with the newest. A row sorts level with its own copy.
  order: (a: Row, b: Row) => number
  newestFirst: boolean
  key: (row: Row) => string | number
  // What the route returns for the filters: the newest that match, or, given the newest row held, what came after it.
  load: (query: Query, newest: Row | undefined) => Promise<FeedPage<Row>>
  // The filters; a change of them starts the list again from a fresh load.
  query?: () => Query
  // Whether a pushed row is one the route returns for the filters; without it, every pushed row is kept.
  matches?: (query: Query, row: Row) => boolean
  // The most rows held: the newest are kept. Without it, every row is.
  ceiling?: number
}

/**
 * A list that follows a feed: what the route returns for the filters at first, then each pushed row the filters let
 * through, merged by key in the list's order, each once. Each time the socket connects, what the route returns given
 * the newest row held is merged in too. A load asked for filters since changed is dropped. `loaded` says a load answered
 * for the current topic and filters. `more` says that rows that match are not shown: the route had more than it sent,
 * or the oldest went over the ceiling.
 */
export function useFeedList<Row, Query = void>(options: FeedListOptions<Row, Query>) {
  const rows = shallowRef<Row[]>([]) as Ref<Row[]>
  const more = ref(false)
  const total = ref<number | null>(null)
  const loading = ref(true)
  const error = ref('')
  let generation = 0
  let loadSeq = 0
  let lastTotalSeq = 0
  // Whether a load answered for the current topic and filters: until one has, a pushed row is no place to load after.
  const loaded = ref(false)
  // Per-in-flight-load keys of rows pushed while that load is under way, which its total may not count.
  const inFlightPushes = new Set<Set<string | number>>()
  let stop: (() => void) | undefined
  let mounted = false

  const currentQuery = () => (options.query ? options.query() : (undefined as Query))
  const newest = () =>
    !loaded.value
      ? undefined
      : options.newestFirst
        ? rows.value[0]
        : rows.value[rows.value.length - 1]

  // Merges rows the list does not hold yet; returns those it added. Rows that each sort strictly past the newest held
  // join that end without a look at the rest (a held row sorts level with its copy, so none of them is held), which
  // keeps a long list that grows a row at a time from being sorted whole each time.
  function merge(incoming: Row[]) {
    if (!incoming.length) return incoming
    const sorted = [...incoming].sort(options.order)
    const newestHeld = options.newestFirst ? rows.value[0] : rows.value[rows.value.length - 1]
    const run =
      newestHeld === undefined
        ? sorted
        : options.newestFirst
          ? [...sorted, newestHeld]
          : [newestHeld, ...sorted]
    let previous: Row | undefined
    const strictlyInOrder = run.every(row => {
      const after = previous === undefined || options.order(previous, row) < 0
      previous = row
      return after
    })
    if (strictlyInOrder) {
      return place(
        sorted,
        options.newestFirst ? [...sorted, ...rows.value] : [...rows.value, ...sorted]
      )
    }
    const held = new Set(rows.value.map(options.key))
    const fresh = incoming.filter(row => !held.has(options.key(row)))
    if (!fresh.length) return fresh
    return place(fresh, [...rows.value, ...fresh].sort(options.order))
  }

  // Holds the merged rows, the newest up to the ceiling; returns those added.
  function place(fresh: Row[], merged: Row[]) {
    if (options.ceiling !== undefined && merged.length > options.ceiling) {
      more.value = true
      rows.value = options.newestFirst
        ? merged.slice(0, options.ceiling)
        : merged.slice(-options.ceiling)
    } else {
      rows.value = merged
    }
    return fresh
  }

  async function load(): Promise<Row[]> {
    const asked = generation
    const seq = ++loadSeq
    const pushed = new Set<string | number>()
    inFlightPushes.add(pushed)
    try {
      const page = await options.load(currentQuery(), newest())
      if (asked !== generation) return []
      // Whichever load answers for the current filters, the list is loaded: a failure of another one is behind it.
      error.value = ''
      loading.value = false
      loaded.value = true
      merge(page.rows)
      more.value ||= page.more ?? false
      if (page.total !== undefined && seq > lastTotalSeq) {
        lastTotalSeq = seq
        const loadedKeys = new Set(page.rows.map(options.key))
        total.value = page.total + [...pushed].filter(key => !loadedKeys.has(key)).length
      }
    } finally {
      inFlightPushes.delete(pushed)
    }
    return []
  }

  function onPushed(pushed: Row[]) {
    const query = currentQuery()
    const fresh = merge(pushed.filter(row => !options.matches || options.matches(query, row)))
    for (const set of inFlightPushes) {
      for (const row of fresh) set.add(options.key(row))
    }
    if (total.value !== null) total.value += fresh.length
  }

  // The end of a load the list waits for: its error, unless the filters or topic changed or another load succeeded.
  async function settle(pending: Promise<unknown>, current: number) {
    try {
      await pending
      if (current === generation) error.value = ''
    } catch (err) {
      if (current === generation && !loaded.value)
        error.value = err instanceof Error ? err.message : 'Failed to load'
    }
    if (current === generation) loading.value = false
  }

  function resetList() {
    loadSeq = 0
    lastTotalSeq = 0
    inFlightPushes.clear()
    loaded.value = false
    rows.value = []
    more.value = false
    total.value = null
    loading.value = true
    error.value = ''
  }

  async function restart() {
    const current = ++generation
    resetList()
    await settle(load(), current)
  }

  async function subscribe(topic: string | null) {
    stop?.()
    stop = undefined
    const current = ++generation
    resetList()
    if (topic === null) {
      loading.value = false
      return
    }
    const feed = watchFeed(topic, load, onPushed)
    stop = feed.stop
    await settle(feed.first, current)
  }

  if (options.query) {
    watch(options.query, () => {
      if (mounted && toValue(options.topic) !== null) void restart()
    })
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
    stop?.()
    stop = undefined
  })

  return { rows, loaded, more, total, loading, error }
}

import { computed, ref, watch } from 'vue'

/**
 * The rows of a view that arrived after its first load, marked until each is chosen, for a view that keeps its chosen
 * row as pushes add rows. `keys` gives the keys of the rows held once the view has loaded, and null while it is closed
 * or loading, which forgets everything: the first keys after it are the rows already there. The chosen row
 * (`selected`) is seen. `unnoticed` says a new row came since the list was last opened (`notice`), for a dot on a
 * dropdown's trigger. Nothing is kept beyond the view.
 */
export function useNewRows(keys: () => string[] | null, selected: () => string) {
  const known = ref<Set<string> | null>(null)
  const seen = ref(new Set<string>())
  const noticed = ref(new Set<string>())

  watch(
    keys,
    next => {
      if (next === null) {
        known.value = null
        seen.value = new Set()
        noticed.value = new Set()
      } else if (known.value === null) {
        known.value = new Set(next)
      }
    },
    { immediate: true }
  )

  const fresh = computed(() => {
    const held = keys()
    const before = known.value
    if (held === null || before === null) return new Set<string>()
    return new Set(held.filter(key => !before.has(key) && !seen.value.has(key)))
  })

  watch(
    [selected, fresh],
    ([key]) => {
      if (fresh.value.has(key)) seen.value = new Set([...seen.value, key])
    },
    { immediate: true }
  )

  const unnoticed = computed(() => [...fresh.value].some(key => !noticed.value.has(key)))

  function notice() {
    noticed.value = new Set([...noticed.value, ...fresh.value])
  }

  return { isNew: (key: string) => fresh.value.has(key), unnoticed, notice }
}

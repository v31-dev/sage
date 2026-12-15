import { nextTick, toValue, watch, type MaybeRefOrGetter, type Ref } from 'vue'

// How close to the bottom (px) a view counts as following.
const FOLLOWING = 50

/**
 * Keeps a scrolled list at its newest line while it is at the bottom: each time `last` (the newest line's key) changes,
 * the view, measured before the new lines show, scrolls to its end if it was within `FOLLOWING` of it.
 */
export function useFollowTail(viewport: Ref<HTMLElement | null>, last: MaybeRefOrGetter<unknown>) {
  function atBottom() {
    const view = viewport.value
    return !view || view.scrollHeight - (view.scrollTop + view.clientHeight) <= FOLLOWING
  }

  watch(
    () => toValue(last),
    async () => {
      if (!atBottom() || !viewport.value) return
      await nextTick()
      if (viewport.value) viewport.value.scrollTop = viewport.value.scrollHeight
    }
  )
}

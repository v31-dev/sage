import { useMediaQuery } from '@vueuse/core'

// Whether the window is at least Tailwind's `md` breakpoint (48rem): a list renders as a table from there and as cards
// below it, only one of them at a time.
export function useDesktop() {
  return useMediaQuery('(min-width: 48rem)')
}

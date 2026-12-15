import { useMediaQuery } from '@vueuse/core'

// Whether the window is at least Tailwind's `xl` breakpoint (80rem): a list renders as a table from there and as cards
// below it, only one of them at a time. From `xl` the content beside the open sidebar is wide enough for every table.
export function useDesktop() {
  return useMediaQuery('(min-width: 80rem)')
}

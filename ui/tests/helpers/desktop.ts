import { ref } from 'vue'

// Stands in for `@/composables/useDesktop` in a test that mocks it with
// `vi.mock('@/composables/useDesktop', () => import('../helpers/desktop'))`: set `desktop.value` for a narrow window.
export const desktop = ref(true)

export const useDesktop = () => desktop

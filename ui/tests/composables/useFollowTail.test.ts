import { defineComponent, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { useFollowTail } from '@/composables/useFollowTail'

// A view of `height` showing `content`, scrolled to `top`.
function view(content: number, height: number, top: number) {
  const element = document.createElement('div')
  Object.defineProperty(element, 'scrollHeight', { get: () => content })
  Object.defineProperty(element, 'clientHeight', { get: () => height })
  element.scrollTop = top
  return element
}

function follow(element: HTMLElement) {
  const viewport = ref<HTMLElement | null>(element)
  const last = ref(1)
  mount(
    defineComponent({
      setup() {
        useFollowTail(viewport, last)
        return () => null
      },
    })
  )
  return last
}

describe('useFollowTail', () => {
  it.each([
    ['at the bottom', 600, 1000],
    ['within 50 px of it', 560, 1000],
    ['scrolled up', 300, 300],
  ])(
    'when a line arrives, a view %s (scrolled to %i) ends scrolled to %i',
    async (_name, top, after) => {
      const element = view(1000, 400, top)
      const last = follow(element)

      last.value = 2
      await nextTick()
      await nextTick()

      expect(element.scrollTop).toBe(after)
    }
  )
})

import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent } from 'vue'
import { useDesktop } from '@/composables/useDesktop'

// happy-dom's window, 1024 px wide unless resized.
const happyDOM = (
  window as unknown as { happyDOM: { setWindowSize(size: { width: number }): void } }
).happyDOM

function desktopAt(width: number) {
  happyDOM.setWindowSize({ width })
  let desktop!: ReturnType<typeof useDesktop>
  mount(
    defineComponent({
      setup() {
        desktop = useDesktop()
        return () => null
      },
    })
  )
  return desktop.value
}

afterEach(() => happyDOM.setWindowSize({ width: 1024 }))

describe('useDesktop', () => {
  it.each([
    [1440, true],
    [1280, true],
    [1279, false],
    [768, false],
    [375, false],
  ])('at %i px wide is %s, from Tailwind xl (80rem)', (width, expected) => {
    expect(desktopAt(width)).toBe(expected)
  })
})

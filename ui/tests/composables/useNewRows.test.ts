import { defineComponent, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { useNewRows } from '@/composables/useNewRows'

function mountRows() {
  const keys = ref<string[] | null>(null)
  const selected = ref('')
  let rows!: ReturnType<typeof useNewRows>
  mount(
    defineComponent({
      setup() {
        rows = useNewRows(
          () => keys.value,
          () => selected.value
        )
        return () => null
      },
    })
  )
  return { keys, selected, rows }
}

describe('useNewRows', () => {
  it('marks the rows that come after the first load until each is chosen', async () => {
    const { keys, selected, rows } = mountRows()
    keys.value = ['a', 'b']
    selected.value = 'a'
    await nextTick()
    expect(['a', 'b'].map(rows.isNew)).toEqual([false, false])

    keys.value = ['c', 'd', 'a', 'b']
    await nextTick()
    expect(['c', 'd', 'a', 'b'].map(rows.isNew)).toEqual([true, true, false, false])

    selected.value = 'c'
    await nextTick()
    expect(['c', 'd'].map(rows.isNew)).toEqual([false, true])

    selected.value = 'a'
    await nextTick()
    expect(rows.isNew('c')).toBe(false)
  })

  it('does not mark a row that is chosen as it comes', async () => {
    const { keys, selected, rows } = mountRows()
    keys.value = ['a']
    selected.value = 'a'
    await nextTick()

    keys.value = ['b']
    selected.value = 'b'
    await nextTick()
    expect(rows.isNew('b')).toBe(false)
    expect(rows.unnoticed.value).toBe(false)
  })

  it('says a new row came until the list is opened, keeping the rows marked', async () => {
    const { keys, rows } = mountRows()
    keys.value = ['a']
    await nextTick()
    expect(rows.unnoticed.value).toBe(false)

    keys.value = ['b', 'a']
    await nextTick()
    expect(rows.unnoticed.value).toBe(true)

    rows.notice()
    await nextTick()
    expect(rows.unnoticed.value).toBe(false)
    expect(rows.isNew('b')).toBe(true)

    keys.value = ['c', 'b', 'a']
    await nextTick()
    expect(rows.unnoticed.value).toBe(true)
  })

  it('forgets everything while the view is closed or loading, and starts again from its next load', async () => {
    const { keys, rows } = mountRows()
    keys.value = ['a']
    await nextTick()
    keys.value = ['b', 'a']
    await nextTick()
    expect(rows.isNew('b')).toBe(true)

    keys.value = null
    await nextTick()
    expect(rows.isNew('b')).toBe(false)
    expect(rows.unnoticed.value).toBe(false)

    keys.value = ['c', 'b', 'a']
    await nextTick()
    expect(['c', 'b', 'a'].map(rows.isNew)).toEqual([false, false, false])
  })
})

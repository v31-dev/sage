import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import DatabaseBanner from '@/components/layout/DatabaseBanner.vue'
import type { AppInfo } from '@/services/api'
import { useAppStore } from '@/stores/app'

beforeEach(() => setActivePinia(createPinia()))

describe('the database banner', () => {
  it('shows why the database cannot be written, until it can', async () => {
    const store = useAppStore()
    const wrapper = mount(DatabaseBanner)
    expect(wrapper.text()).toBe('')

    const problem = "Sage can't write to its database: it is locked."
    store.info = { state: 'running', database: problem } as AppInfo
    await nextTick()
    expect(wrapper.text()).toContain(problem)
    expect(wrapper.text()).toContain('changes may be refused')

    store.info = { state: 'running', database: null } as AppInfo
    await nextTick()
    expect(wrapper.text()).toBe('')
  })
})

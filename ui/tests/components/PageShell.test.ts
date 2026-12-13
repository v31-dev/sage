import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PageShell from '@/components/PageShell.vue'

describe('PageShell', () => {
  it('renders default width and scrollable layout', () => {
    const wrapper = mount(PageShell, { slots: { default: '<p>Hello</p>' } })
    expect(wrapper.text()).toBe('Hello')
    expect(wrapper.find('main').classes()).toContain('py-6')
    expect(wrapper.find('main > div').classes()).toContain('max-w-7xl')
  })

  it('supports narrow width and full-height flex layout', () => {
    const wrapper = mount(PageShell, { props: { width: 'narrow', fullHeight: true } })
    expect(wrapper.find('main').classes()).toContain('overflow-hidden')
    expect(wrapper.find('main > div').classes()).toContain('max-w-3xl')
    expect(wrapper.find('main > div').classes()).toContain('min-h-0')
  })
})

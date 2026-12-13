import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PageShell from '@/components/PageShell.vue'

describe('PageShell', () => {
  it('renders default width and full-height flex centering capability', () => {
    const wrapper = mount(PageShell, { slots: { default: '<p>Hello</p>' } })
    expect(wrapper.text()).toBe('Hello')
    expect(wrapper.find('main').classes()).toContain('flex-col')
    expect(wrapper.find('main > div').classes()).toContain('max-w-7xl')
    expect(wrapper.find('main > div').classes()).toContain('flex-1')
    expect(wrapper.find('main > div').classes()).toContain('py-6')
  })

  it('supports narrow width and full-height overflow-hidden layout', () => {
    const wrapper = mount(PageShell, { props: { width: 'narrow', fullHeight: true } })
    expect(wrapper.find('main').classes()).toContain('overflow-hidden')
    expect(wrapper.find('main > div').classes()).toContain('max-w-3xl')
    expect(wrapper.find('main > div').classes()).toContain('min-h-0')
  })
})

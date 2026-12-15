import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PageShell from '@/components/PageShell.vue'

describe('PageShell', () => {
  it('renders default width and full-height flex centering capability', () => {
    const wrapper = mount(PageShell, { slots: { default: '<p>Hello</p>' } })
    expect(wrapper.text()).toBe('Hello')
    expect(wrapper.classes()).toContain('flex-col')
    expect(wrapper.get(':scope > div').classes()).toContain('max-w-7xl')
    expect(wrapper.get(':scope > div').classes()).toContain('flex-1')
    expect(wrapper.get(':scope > div').classes()).toContain('py-6')
  })

  it('is no landmark of its own: the shell holds the one main', () => {
    expect(mount(PageShell).find('main').exists()).toBe(false)
  })

  it('supports narrow width and full-height overflow-hidden layout', () => {
    const wrapper = mount(PageShell, { props: { width: 'narrow', fullHeight: true } })
    expect(wrapper.classes()).toContain('overflow-hidden')
    expect(wrapper.get(':scope > div').classes()).toContain('max-w-3xl')
    expect(wrapper.get(':scope > div').classes()).toContain('min-h-0')
  })
})

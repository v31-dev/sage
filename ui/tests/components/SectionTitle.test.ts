import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import SectionTitle from '@/components/SectionTitle.vue'

describe('a section title', () => {
  it('names its info tip, which says what the section is', () => {
    const wrapper = mount(SectionTitle, {
      props: { title: 'Volumes', tooltip: 'Data kept across deploys' },
    })

    expect(wrapper.text()).toContain('Volumes')
    expect(wrapper.get('button').attributes('aria-label')).toBe('Help')
  })

  it('has no tip without one', () => {
    expect(
      mount(SectionTitle, { props: { title: 'Volumes' } })
        .find('button')
        .exists()
    ).toBe(false)
  })
})

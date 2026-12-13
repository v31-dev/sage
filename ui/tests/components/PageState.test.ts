import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PageState from '@/components/PageState.vue'

describe('PageState', () => {
  it('renders a loading indicator with a label', () => {
    const wrapper = mount(PageState, {
      props: { kind: 'loading', title: 'Loading workers...' },
    })
    expect(wrapper.find('[data-page-state="loading"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Loading workers...')
  })

  it('renders an error card with title, description, and action button', async () => {
    const wrapper = mount(PageState, {
      props: {
        kind: 'error',
        title: 'Failed to load',
        description: 'Connection refused',
        actionLabel: 'Retry',
      },
    })
    expect(wrapper.find('[data-page-state="error"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Failed to load')
    expect(wrapper.text()).toContain('Connection refused')
    await wrapper.find('button').trigger('click')
    expect(wrapper.emitted('action')).toHaveLength(1)
  })

  it('renders a not-found card with a router link action', () => {
    const wrapper = mount(PageState, {
      props: {
        kind: 'notFound',
        title: 'Application not found',
        actionLabel: 'Back to Applications',
        actionTo: '/applications',
      },
      global: { stubs: { RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } } },
    })
    expect(wrapper.find('[data-page-state="notFound"]').exists()).toBe(true)
    expect(wrapper.find('a').attributes('href')).toBe('/applications')
    expect(wrapper.text()).toContain('Back to Applications')
  })

  it('renders an empty state with a custom action slot', () => {
    const wrapper = mount(PageState, {
      props: { kind: 'empty', title: 'No volumes', description: 'Add a volume to persist data.' },
      slots: { action: '<button data-add>Add Volume</button>' },
    })
    expect(wrapper.find('[data-page-state="empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-add]').text()).toBe('Add Volume')
  })
})

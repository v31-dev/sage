import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ActionButton from '@/components/ActionButton.vue'

function action(props: { disabled?: boolean; reason?: string } = {}) {
  const onClick = vi.fn()
  const wrapper = mount(ActionButton, {
    props,
    attrs: { class: 'flex-1', onClick, 'aria-haspopup': 'dialog' },
    slots: { default: 'Deploy' },
    attachTo: document.body,
  })
  return { wrapper, onClick }
}

describe('an action button', () => {
  it('lays out by its wrapper and hands every other attribute to the button', async () => {
    const { wrapper, onClick } = action()

    expect(wrapper.get('span').classes()).toContain('flex-1')
    expect(wrapper.get('button').attributes('aria-haspopup')).toBe('dialog')
    expect(wrapper.get('button').text()).toBe('Deploy')
    await wrapper.get('button').trigger('click')
    expect(onClick).toHaveBeenCalledOnce()
  })

  it('without a reason, offers no tooltip and no extra stop for the keyboard', () => {
    const { wrapper } = action()

    expect(wrapper.find('[data-action-reason]').exists()).toBe(false)
    expect(wrapper.get('span').attributes('tabindex')).toBeUndefined()
  })

  it('tells why it is disabled, reachable by the keyboard, and does nothing when clicked', async () => {
    const { wrapper, onClick } = action({ disabled: true, reason: 'The application has no image.' })
    const reason = wrapper.get('[data-action-reason]')
    expect(reason.attributes('tabindex')).toBe('0')
    expect(reason.classes()).toContain('flex-1')

    await reason.trigger('focus')
    await flushPromises()
    expect(document.body.querySelector('[role="tooltip"]')?.textContent?.trim()).toBe(
      'The application has no image.'
    )
    await wrapper.get('button').trigger('click')
    expect(onClick).not.toHaveBeenCalled()
  })
})

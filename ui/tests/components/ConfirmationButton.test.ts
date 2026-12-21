import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Trash } from '@lucide/vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import IconButton from '@/components/IconButton.vue'
import type { AppInfo } from '@/services/api'
import { useAppStore } from '@/stores/app'
import { itWhileBlocked } from '../helpers/admission'

function mountButton(
  props: {
    iconOnly?: boolean
    destructive?: boolean
    disabled?: boolean
    disabledReason?: string
    confirmPhrase?: string
  } = {}
) {
  return mount(ConfirmationButton, {
    props: {
      triggerText: 'Delete',
      title: 'Delete Domain',
      body: 'Are you sure?',
      icon: Trash,
      onConfirm: vi.fn(async () => {}),
      ...props,
    },
    attachTo: document.body,
  })
}

describe('ConfirmationButton', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    document.body.innerHTML = ''
  })
  it('shows the icon alone, named by its trigger text', () => {
    const wrapper = mountButton({ iconOnly: true })
    const button = wrapper.get('button')
    expect(button.text()).toBe('')
    expect(button.attributes('aria-label')).toBe('Delete')
    expect(button.find('svg').exists()).toBe(true)
    wrapper.unmount()
  })

  it('gives the icon the reason it is disabled as its tooltip, and its name otherwise', () => {
    const reason = 'Deleting a volume needs every container stopped.'
    const disabled = mountButton({ iconOnly: true, disabled: true, disabledReason: reason })
    expect(disabled.findComponent(IconButton).props('tooltip')).toBe(reason)
    disabled.unmount()

    const enabled = mountButton({ iconOnly: true, disabledReason: reason })
    expect(enabled.findComponent(IconButton).props('tooltip')).toBeUndefined()
    enabled.unmount()
  })

  it('tints a destructive icon instead of filling the button', () => {
    const wrapper = mountButton({ iconOnly: true, destructive: true })
    const classes = wrapper.get('button').classes()
    expect(classes).toContain('text-destructive')
    expect(classes).not.toContain('bg-destructive')
    wrapper.unmount()
  })

  it('opens the confirmation from the icon, confirmed by the trigger text', async () => {
    const wrapper = mountButton({ iconOnly: true, destructive: true })
    await wrapper.get('button').trigger('click')
    await flushPromises()
    const confirm = [...document.body.querySelectorAll('button')].find(
      button => button.textContent?.trim() === 'Delete'
    )
    expect(confirm).toBeDefined()
    wrapper.unmount()
  })

  it('opens nothing from a disabled icon', async () => {
    const wrapper = mountButton({ iconOnly: true, destructive: true, disabled: true })
    await wrapper.get('[data-icon-button]').trigger('click')
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(document.body.querySelector('[role=dialog]')).toBeNull()
    wrapper.unmount()
  })

  it('keeps the labelled button by default', () => {
    const wrapper = mountButton({ destructive: true })
    const button = wrapper.get('button')
    expect(button.text()).toBe('Delete')
    expect(button.attributes('aria-label')).toBeUndefined()
    wrapper.unmount()
  })

  const dialog = () => document.body.querySelector('[role=dialog]')
  const confirm = () =>
    [...dialog()!.querySelectorAll('button')].find(
      button => button.textContent?.trim() === 'Delete'
    )!
  const phrase = () => document.body.querySelector<HTMLInputElement>('#confirm-phrase')!
  async function type(text: string) {
    phrase().value = text
    phrase().dispatchEvent(new Event('input'))
    await flushPromises()
  }

  it.each([false, true])(
    'checks the live refusal at both trigger and submission (icon only %s)',
    async iconOnly => {
      const wrapper = mountButton({ confirmPhrase: 'delete', iconOnly })
      await wrapper.get('button').trigger('click')
      await flushPromises()
      await wrapper.setProps({ disabled: true, disabledReason: 'The worker is busy.' })
      expect(dialog()!.textContent).toContain('The worker is busy.')
      await wrapper.setProps({ disabled: false })
      expect(dialog()!.textContent).not.toContain('The worker is busy.')
      expect(confirm().disabled).toBe(true)
      await type('delete')
      expect(confirm().disabled).toBe(false)
      await wrapper.setProps({ disabled: true, disabledReason: 'The worker is offline.' })
      expect(wrapper.get('button').attributes('disabled')).toBeDefined()
      expect(confirm().disabled).toBe(true)
      expect(dialog()!.textContent).toContain('The worker is offline.')
      await wrapper.setProps({ disabledReason: undefined })
      expect(confirm().disabled).toBe(true)
      expect(dialog()!.textContent).toContain('This action is unavailable.')
      // Bypass the native disabled state to exercise the submit handler's own guard.
      confirm().disabled = false
      confirm().click()
      confirm().disabled = true
      expect(wrapper.props('onConfirm')).not.toHaveBeenCalled()
      await wrapper.setProps({ disabled: false })
      expect(phrase().value).toBe('delete')
      expect(confirm().disabled).toBe(false)
      confirm().click()
      expect(wrapper.props('onConfirm')).toHaveBeenCalledOnce()
    }
  )

  it('keeps an in-flight confirmation pending when the action becomes unavailable', async () => {
    const wrapper = mountButton()
    let finish!: () => void
    const onConfirm = vi.fn(() => new Promise<void>(resolve => (finish = resolve)))
    await wrapper.setProps({ onConfirm })
    await wrapper.get('button').trigger('click')
    await flushPromises()
    confirm().click()
    await wrapper.setProps({ disabled: true, disabledReason: 'Deletion in progress.' })
    expect(dialog()!.textContent).not.toContain('Deletion in progress.')
    await wrapper.setProps({ disabled: false })
    expect(confirm().disabled).toBe(true)
    expect(onConfirm).toHaveBeenCalledOnce()
    finish()
    await flushPromises()
    expect(document.body.querySelector('[role=dialog]')).toBeNull()
  })

  itWhileBlocked(
    'blocks triggers and open confirmations while Sage is %s and recovers on resume',
    async state => {
      const store = useAppStore()
      store.info = { state: 'running' } as AppInfo
      const wrapper = mountButton({ iconOnly: true })

      await wrapper.get('button').trigger('click')
      await flushPromises()
      expect(confirm().disabled).toBe(false)

      store.setState(state)
      await flushPromises()
      expect(wrapper.findComponent(IconButton).props('disabled')).toBe(true)
      expect(wrapper.findComponent(IconButton).props('tooltip')).toBe(`Sage is ${state}.`)
      expect(confirm().disabled).toBe(true)
      expect(dialog()!.textContent).toContain(`Sage is ${state}.`)
      confirm().click()
      expect(wrapper.props('onConfirm')).not.toHaveBeenCalled()

      store.setState('running')
      await flushPromises()
      expect(wrapper.findComponent(IconButton).props('disabled')).toBe(false)
      expect(confirm().disabled).toBe(false)
      confirm().click()
      expect(wrapper.props('onConfirm')).toHaveBeenCalledOnce()
      wrapper.unmount()
    }
  )

  describe('with a phrase to type', () => {
    beforeEach(() => {
      document.body.innerHTML = ''
    })

    it('enables the confirmation only once the phrase is typed exactly', async () => {
      const wrapper = mountButton({ confirmPhrase: 'DELETE S3' })
      await wrapper.get('button').trigger('click')
      await flushPromises()

      expect(document.body.textContent).toContain('Type “DELETE S3” to confirm')
      expect(confirm().disabled).toBe(true)
      await type('delete s3')
      expect(confirm().disabled).toBe(true)
      await type('DELETE S3 ')
      expect(confirm().disabled).toBe(true)
      await type('DELETE S3')
      expect(confirm().disabled).toBe(false)
      wrapper.unmount()
    })

    it('asks for the phrase again each time it opens', async () => {
      const wrapper = mountButton({ confirmPhrase: 'DELETE S3' })
      await wrapper.get('button').trigger('click')
      await flushPromises()
      await type('DELETE S3')
      ;[...dialog()!.querySelectorAll('button')]
        .find(button => button.textContent?.trim() === 'Close')!
        .click()
      await flushPromises()
      expect(dialog()).toBeNull()
      await wrapper.get('button').trigger('click')
      await flushPromises()

      expect(phrase().value).toBe('')
      expect(confirm().disabled).toBe(true)
      wrapper.unmount()
    })

    it('asks for no phrase without one', async () => {
      const wrapper = mountButton()
      await wrapper.get('button').trigger('click')
      await flushPromises()

      expect(document.body.querySelector('#confirm-phrase')).toBeNull()
      expect(confirm().disabled).toBe(false)
      wrapper.unmount()
    })
  })
})

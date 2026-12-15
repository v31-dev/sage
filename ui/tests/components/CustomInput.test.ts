import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import CustomInput from '@/components/CustomInput.vue'

type Field = 'input' | 'textarea'

function field(type: Field, props: { secret?: boolean; modelValue?: string } = {}) {
  return mount(CustomInput, {
    props: { type, ...props },
    attrs: { id: 'token' },
    global: {
      stubs: { CopyButton: { props: ['text'], template: '<span data-copy>{{ text }}</span>' } },
    },
  })
}

// Whether the field paints its text as bullets: happy-dom drops the non-standard `text-security` style, so the toggle's
// icon tells it, an open eye offering to show the text.
const masked = (wrapper: ReturnType<typeof field>) => wrapper.find('button svg.lucide-eye').exists()

describe.each(['input', 'textarea'] as const)('a custom %s', type => {
  it('passes its attributes to the field and shows plain text', () => {
    const wrapper = field(type, { modelValue: 'hello' })

    expect((wrapper.get('#token').element as HTMLInputElement).value).toBe('hello')
    expect(wrapper.find('button').exists()).toBe(false)
    expect(wrapper.find('[data-copy]').exists()).toBe(false)
  })

  it('hands what is typed back to its model', async () => {
    const wrapper = field(type, { modelValue: '' })

    await wrapper.get('#token').setValue('typed')

    expect(wrapper.emitted('update:modelValue')).toEqual([['typed']])
  })

  it('masks a secret until shown, and masks it again on request', async () => {
    const wrapper = field(type, { secret: true, modelValue: 's3cr3t' })
    expect(masked(wrapper)).toBe(true)
    expect(wrapper.get('button').attributes()).toMatchObject({
      'aria-label': 'Show',
      'aria-pressed': 'false',
    })

    await wrapper.get('button').trigger('click')
    expect(masked(wrapper)).toBe(false)
    expect(wrapper.get('button').attributes()).toMatchObject({
      'aria-label': 'Hide',
      'aria-pressed': 'true',
    })

    await wrapper.get('button').trigger('click')
    expect(masked(wrapper)).toBe(true)
  })

  it('offers to copy a secret, whose masking is only painted, once it has a value', () => {
    expect(field(type, { secret: true, modelValue: 's3cr3t' }).get('[data-copy]').text()).toBe(
      's3cr3t'
    )
    expect(field(type, { secret: true, modelValue: '' }).find('[data-copy]').exists()).toBe(false)
  })
})

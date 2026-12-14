import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PercentageBar from '@/components/PercentageBar.vue'
import { TONES } from '@/lib/tone'

const progress = {
  name: 'ProgressProbe',
  props: ['modelValue'],
  template: '<div data-progress />',
}

function bar(value: number, bare = false) {
  return mount(PercentageBar, { props: { value, bare }, global: { stubs: { Progress: progress } } })
}

describe('the percentage bar', () => {
  it.each([
    [0, 'success'],
    [49.9, 'success'],
    [50, 'warning'],
    [69.9, 'warning'],
    [70, 'error'],
    [100, 'error'],
  ] as const)('at %s%% is %s', (value, tone) => {
    const wrapper = bar(value)

    expect(wrapper.get('span').classes()).toContain(TONES[tone].text)
    expect(wrapper.get('[data-progress]').classes()).toContain(TONES[tone].bar)
  })

  it('reads the percentage to one decimal', () => {
    expect(bar(42.345).get('span').text()).toBe('42.3%')
  })

  it.each([
    [130, 100],
    [-5, 0],
    [Number.NaN, 0],
    [42.5, 42.5],
  ])('fills the bar for %s to %s, keeping the reading as it is', (value, filled) => {
    expect(bar(value).findComponent({ name: 'ProgressProbe' }).props('modelValue')).toBe(filled)
  })

  it('leaves the reading out when bare', () => {
    expect(bar(42, true).find('span').exists()).toBe(false)
  })
})

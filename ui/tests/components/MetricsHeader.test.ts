import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import MetricsHeader from '@/components/MetricsHeader.vue'
import type { MetricsPeriod } from '@/services/api'

function shown(period: MetricsPeriod = '1h', description?: string) {
  const wrapper = mount(MetricsHeader, {
    props: {
      title: 'worker-01',
      description,
      period,
      'onUpdate:period': (next: MetricsPeriod) => wrapper.setProps({ period: next }),
    },
  })
  return wrapper
}

const item = (wrapper: ReturnType<typeof shown>, period: string) =>
  wrapper.findAll('[data-period]').find(found => found.text() === period)!

describe('the metrics header', () => {
  it('shows the title, the description when there is one, and the periods with the chosen one on', () => {
    const wrapper = shown('24h', '100.64.0.2 • 4 cores')

    expect(wrapper.text()).toContain('worker-01')
    expect(wrapper.get('[data-metrics-description]').text()).toBe('100.64.0.2 • 4 cores')
    expect(wrapper.findAll('[data-period]').map(found => found.text())).toEqual(['1h', '24h', '1w'])
    expect(item(wrapper, '24h').attributes('data-state')).toBe('on')
    expect(item(wrapper, '1h').attributes('data-state')).toBe('off')
    expect(shown().find('[data-metrics-description]').exists()).toBe(false)
  })

  it('chooses the period clicked', async () => {
    const wrapper = shown('1h')

    await item(wrapper, '1w').trigger('click')

    expect(wrapper.emitted('update:period')).toEqual([['1w']])
    expect(item(wrapper, '1w').attributes('data-state')).toBe('on')
  })

  it('keeps the period when the chosen one is clicked again', async () => {
    const wrapper = shown('1h')

    await item(wrapper, '1h').trigger('click')

    expect(wrapper.emitted('update:period')).toBeUndefined()
    expect(item(wrapper, '1h').attributes('data-state')).toBe('on')
  })
})

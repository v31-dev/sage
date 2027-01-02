import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ContainerCharts from '@/components/ContainerCharts.vue'
import MetricChart from '@/components/MetricChart.vue'
import MetricsHeader from '@/components/MetricsHeader.vue'
import SystemMetric from '@/components/SystemMetric.vue'
import ApplicationMetrics from '@/pages/Application/Metrics.vue'
import System from '@/pages/System.vue'
import WorkerMetrics from '@/pages/WorkerMetrics.vue'
import { fetchApplicationMetrics, type AppInfo } from '@/services/api'
import { useAppStore } from '@/stores/app'

const params: Record<string, string> = {}
vi.mock('vue-router', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => ({ params }),
}))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchApplicationMetrics: vi.fn(),
}))

const point = {
  ts: '2026-12-14T09:00:00Z',
  cpu_pct: 5,
  mem_used_mb: 120,
  net_rx_kbps: 10,
  net_tx_kbps: 5,
}

let mounted: { unmount: () => void } | undefined

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(fetchApplicationMetrics).mockReset()
})

afterEach(() => {
  mounted?.unmount()
  mounted = undefined
})

describe('the application metrics page', () => {
  async function shown() {
    Object.assign(params, { projectId: 'demo', appId: 'web' })
    const wrapper = mount(ApplicationMetrics, {
      global: {
        stubs: {
          MetricChart: { props: ['title', 'yMax', 'limits'], template: '<div data-chart />' },
        },
      },
    })
    mounted = wrapper
    await flushPromises()
    return wrapper
  }

  it("charts each container of the application by its worker over the application's last hour", async () => {
    vi.mocked(fetchApplicationMetrics).mockResolvedValue([
      { hostname: 'w1', mem_limit_bytes: 512 * 1024 ** 2, metrics: [point] },
      { hostname: 'w2', mem_limit_bytes: 512 * 1024 ** 2, metrics: [point] },
      { hostname: 'w3', mem_limit_bytes: null, metrics: [point] },
    ] as never)
    const wrapper = await shown()

    expect(fetchApplicationMetrics).toHaveBeenCalledWith('demo', 'web', '1h')
    expect(wrapper.findComponent(MetricsHeader).props('title')).toBe('web')
    expect(wrapper.findComponent(ContainerCharts).props('series')).toEqual([
      { label: 'w1', points: [point], memLimitBytes: 512 * 1024 ** 2 },
      { label: 'w2', points: [point], memLimitBytes: 512 * 1024 ** 2 },
      { label: 'w3', points: [point], memLimitBytes: null },
    ])
    const memory = wrapper.findAllComponents(MetricChart)[1]!
    expect(memory.props()).toMatchObject({
      yMax: 512,
      limits: [{ value: 512, label: 'Limit 512 MB' }],
    })
  })

  it('loads the period chosen', async () => {
    vi.mocked(fetchApplicationMetrics).mockResolvedValue([])
    const wrapper = await shown()

    wrapper.findComponent(MetricsHeader).vm.$emit('update:period', '1w')
    await flushPromises()

    expect(fetchApplicationMetrics).toHaveBeenLastCalledWith('demo', 'web', '1w')
  })

  it('says why the metrics could not be loaded', async () => {
    vi.mocked(fetchApplicationMetrics).mockRejectedValue(new Error('Application not found'))
    const wrapper = await shown()

    expect(wrapper.get('[data-page-state="error"]').text()).toContain('Application not found')
  })

  it('shows the error instead of old samples when switching period fails', async () => {
    vi.mocked(fetchApplicationMetrics)
      .mockResolvedValueOnce([{ hostname: 'w1', metrics: [point] }] as never)
      .mockRejectedValueOnce(new Error('Metrics unavailable'))
    const wrapper = await shown()
    expect(wrapper.findComponent(ContainerCharts).exists()).toBe(true)

    wrapper.findComponent(MetricsHeader).vm.$emit('update:period', '24h')
    await flushPromises()

    expect(wrapper.findComponent(ContainerCharts).exists()).toBe(false)
    expect(wrapper.get('[data-page-state="error"]').text()).toContain('Metrics unavailable')
  })
})

describe('the machine metrics pages', () => {
  it("show the manager's own on System, once its name is known", async () => {
    const store = useAppStore()
    const wrapper = mount(System, { global: { stubs: { SystemMetric: true } } })
    mounted = wrapper
    expect(wrapper.findComponent(SystemMetric).exists()).toBe(false)

    store.info = { name: 'sage-manager' } as AppInfo
    await flushPromises()

    expect(wrapper.findComponent(SystemMetric).props('hostname')).toBe('sage-manager')
  })

  it("show the worker's on its Metrics page", () => {
    params.hostname = 'worker-01'
    const wrapper = mount(WorkerMetrics, { global: { stubs: { SystemMetric: true } } })
    mounted = wrapper

    expect(wrapper.findComponent(SystemMetric).props('hostname')).toBe('worker-01')
  })
})

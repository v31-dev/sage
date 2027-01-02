import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MetricsHeader from '@/components/MetricsHeader.vue'
import SystemMetric from '@/components/SystemMetric.vue'
import { fetchWorkerMetrics, type MetricsPoint, type WorkerMetricsResponse } from '@/services/api'

vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchWorkerMetrics: vi.fn(),
}))

const MetricChart = {
  props: ['title', 'unit', 'yMax', 'series', 'data'],
  template: '<div data-chart :data-unit="unit" :data-y-max="yMax">{{ title }}</div>',
}

const minute = (overrides: Partial<MetricsPoint> = {}): MetricsPoint =>
  ({
    ts: '2026-12-14T09:00:00Z',
    cpu_pct: 20,
    mem_used_mb: 1024,
    mem_cached_mb: 512,
    disk_used_gb: 10,
    net_rx_kbps: 1000,
    net_tx_kbps: 500,
    load_avg_1m: null,
    load_avg_5m: null,
    load_avg_15m: null,
    ...overrides,
  }) as MetricsPoint

function response(overrides: Partial<WorkerMetricsResponse> = {}): WorkerMetricsResponse {
  return {
    host: [minute()],
    containers: [],
    meta: { hostname: 'w1', ip: '100.64.0.2', cpu_cores: 4, mem_total_mb: 3934, disk_total_gb: 40 },
    ...overrides,
  }
}

async function shown(answer: WorkerMetricsResponse | Error = response()) {
  if (answer instanceof Error) vi.mocked(fetchWorkerMetrics).mockRejectedValue(answer)
  else vi.mocked(fetchWorkerMetrics).mockResolvedValue(answer)
  const wrapper = mount(SystemMetric, {
    props: { hostname: 'w1' },
    global: { stubs: { MetricChart } },
  })
  await flushPromises()
  return wrapper
}

const titles = (wrapper: Awaited<ReturnType<typeof shown>>, section: string) =>
  wrapper.findAll(`[${section}] [data-chart]`).map(chart => chart.text())

let mounted: Awaited<ReturnType<typeof shown>> | undefined

beforeEach(() => {
  vi.mocked(fetchWorkerMetrics).mockReset()
})

afterEach(() => {
  mounted?.unmount()
  mounted = undefined
})

describe('a machine metrics page', () => {
  it("loads the machine's last hour and sums the machine up, its memory in GB", async () => {
    mounted = await shown()

    expect(fetchWorkerMetrics).toHaveBeenCalledWith('w1', '1h')
    expect(mounted.get('[data-metrics-description]').text()).toBe(
      '100.64.0.2 • 4 cores • 3.8 GB RAM • 40 GB Disk'
    )
  })

  it('charts the host, its memory in GB against the RAM, and the load only when reported', async () => {
    mounted = await shown()
    expect(titles(mounted, 'data-host-charts')).toEqual([
      'CPU Usage',
      'Memory Usage',
      'Network',
      'Disk Usage',
    ])
    const memory = mounted.findAll('[data-chart]').find(chart => chart.text() === 'Memory Usage')!
    expect([memory.attributes('data-unit'), memory.attributes('data-y-max')]).toEqual(['GB', '3.8'])
    mounted.unmount()

    mounted = await shown(response({ host: [minute({ load_avg_1m: 0.5 })] }))
    expect(titles(mounted, 'data-host-charts')).toContain('Load Average')
  })

  it('charts the containers under their own heading only when one has metrics', async () => {
    mounted = await shown(response({ containers: [{ name: 'c1', label: 'shop-web', points: [] }] }))
    expect(mounted.find('[data-container-charts]').exists()).toBe(false)
    mounted.unmount()

    mounted = await shown(
      response({
        containers: [
          {
            name: 'c1',
            label: 'shop-web',
            points: [
              {
                ts: '2026-12-14T09:00:00Z',
                cpu_pct: 5,
                mem_used_mb: 120,
                net_rx_kbps: 10,
                net_tx_kbps: 5,
                disk_used_mb: 1,
              },
            ],
          },
        ],
      })
    )
    expect(mounted.get('[data-container-charts]').text()).toContain('Containers')
    expect(titles(mounted, 'data-container-charts')).toEqual([
      'CPU Usage',
      'Memory Usage',
      'Disk Usage',
      'Network',
    ])
  })

  it('loads the period chosen', async () => {
    mounted = await shown()

    mounted.findComponent(MetricsHeader).vm.$emit('update:period', '24h')
    await flushPromises()

    expect(fetchWorkerMetrics).toHaveBeenLastCalledWith('w1', '24h')
  })

  it('says when nothing has been collected yet', async () => {
    mounted = await shown(response({ host: [] }))

    expect(mounted.get('[data-page-state="empty"]').text()).toContain('No metrics collected yet')
    expect(mounted.find('[data-host-charts]').exists()).toBe(false)
  })

  it('says why the metrics could not be loaded', async () => {
    mounted = await shown(new Error('Worker not found'))

    expect(mounted.get('[data-page-state="error"]').text()).toContain('Worker not found')
  })

  it('shows the error instead of the previous machine samples when switching hostname fails', async () => {
    mounted = await shown()
    expect(mounted.find('[data-host-charts]').exists()).toBe(true)

    vi.mocked(fetchWorkerMetrics).mockRejectedValueOnce(new Error('Worker w2 offline'))
    await mounted.setProps({ hostname: 'w2' })
    await flushPromises()

    expect(mounted.find('[data-host-charts]').exists()).toBe(false)
    expect(mounted.get('[data-page-state="error"]').text()).toContain('Worker w2 offline')
  })
})

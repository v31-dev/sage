import { describe, expect, it } from 'vitest'
import {
  axisLabel,
  countTicks,
  formatAxisValue,
  hostChartData,
  processContainerData,
  workerMetricSummary,
} from '@/lib/metrics'
import { colors } from '@/lib/utils'
import type { ContainerMetricsPoint, MetricsPoint, WorkerMinute } from '@/services/api'

function point(overrides: Partial<ContainerMetricsPoint> = {}): ContainerMetricsPoint {
  return {
    ts: '2026-10-24T10:00:00Z',
    name: 'sage-0123456789abcdef',
    cpu_pct: 12.5,
    mem_used_mb: 128,
    net_rx_kbps: 1234,
    net_tx_kbps: 56,
    disk_used_mb: 10.5,
    ...overrides,
  }
}

// A series under its label: the points' own names are the runtime's, which people don't know.
const series = (label: string, ...points: ContainerMetricsPoint[]) => ({ label, points })

describe('processContainerData', () => {
  it('shows every disk size in GB once one reaches it, and a stopped container with its disk only', () => {
    const stopped = { cpu_pct: null, mem_used_mb: null, net_rx_kbps: null, net_tx_kbps: null }
    const small = processContainerData([series('web', point())])
    expect([small.diskUnit, small.diskMax, small.data[0]!.web_disk_label]).toEqual([
      'MB',
      10.5,
      '10.5 MB',
    ])
    const large = processContainerData([
      series('web', point({ disk_used_mb: 512 })),
      series('db', point({ ...stopped, disk_used_mb: 2560 })),
    ])
    expect([large.diskUnit, large.diskMax]).toEqual(['GB', 2.5])
    expect(large.data[0]).toMatchObject({ web_disk: 0.5, db_disk: 2.5, db_cpu_pct: null })
  })

  it('gives nothing for no containers', () => {
    expect(processContainerData([])).toEqual({
      data: [],
      memMax: 0,
      netMax: 0,
      diskMax: 0,
      diskUnit: 'MB',
      colors: [],
    })
  })

  it('makes one record per timestamp with a value and a label per measure', () => {
    const { data } = processContainerData([series('web', point())])

    expect(data).toHaveLength(1)
    expect(data[0]).toEqual({
      date: new Date('2026-10-24T10:00:00Z'),
      web_cpu_pct: 12.5,
      web_cpu_pct_label: '12.5%',
      web_mem_used_mb: 128,
      web_mem_used_mb_label: '128 MB',
      web_disk: 10.5,
      web_disk_label: '10.5 MB',
      web_net_rx: 1.2,
      web_net_rx_label: '1.2 Mbps',
      web_net_tx: 0.1,
      web_net_tx_label: '0.1 Mbps',
    })
  })

  it.each([
    [1250, 1.3],
    [1249, 1.2],
    [0, 0],
    [50, 0.1],
    [49, 0],
    [999000, 999],
  ])('turns %s kbps into %s Mbps, rounded to one decimal', (kbps, mbps) => {
    const { data } = processContainerData([series('web', point({ net_rx_kbps: kbps }))])
    expect(data[0]!.web_net_rx).toBe(mbps)
  })

  it('shows N/A and keeps null for a measure that is missing', () => {
    const { data } = processContainerData([
      series(
        'web',
        point({ cpu_pct: null, mem_used_mb: null, net_rx_kbps: null, net_tx_kbps: null })
      ),
    ])

    expect(data[0]).toMatchObject({
      web_cpu_pct: null,
      web_cpu_pct_label: 'N/A',
      web_mem_used_mb: null,
      web_mem_used_mb_label: 'N/A',
      web_net_rx: null,
      web_net_rx_label: 'N/A',
      web_net_tx: null,
      web_net_tx_label: 'N/A',
    })
  })

  it('shows 0 as a value, not as N/A', () => {
    const { data } = processContainerData([series('web', point({ cpu_pct: 0, mem_used_mb: 0 }))])

    expect(data[0]).toMatchObject({ web_cpu_pct_label: '0%', web_mem_used_mb_label: '0 MB' })
  })

  it('puts containers that share a timestamp in one record', () => {
    const { data } = processContainerData([
      series('web', point({ cpu_pct: 10 })),
      series('db', point({ cpu_pct: 20 })),
    ])

    expect(data).toHaveLength(1)
    expect(data[0]).toMatchObject({ web_cpu_pct: 10, db_cpu_pct: 20 })
  })

  it('keeps separate records for different timestamps in the order they first appear', () => {
    const { data } = processContainerData([
      series('web', point({ ts: '2026-10-24T10:00:00Z' }), point({ ts: '2026-10-24T10:01:00Z' })),
      series('db', point({ ts: '2026-10-24T09:59:00Z' })),
    ])

    expect(data.map(record => record.date.toISOString())).toEqual([
      '2026-10-24T10:00:00.000Z',
      '2026-10-24T10:01:00.000Z',
      '2026-10-24T09:59:00.000Z',
    ])
  })

  it('reads a timestamp without a timezone the way the browser does', () => {
    const { data } = processContainerData([series('web', point({ ts: '2026-10-24T10:00:00' }))])
    expect(data[0]!.date).toEqual(new Date('2026-10-24T10:00:00'))
  })

  it('tracks the highest memory and network figure over all containers and timestamps', () => {
    const { memMax, netMax } = processContainerData([
      series(
        'web',
        point({ mem_used_mb: 100, net_rx_kbps: 2000, net_tx_kbps: 500 }),
        point({
          ts: '2026-10-24T10:01:00Z',
          mem_used_mb: 300,
          net_rx_kbps: 100,
          net_tx_kbps: 9000,
        })
      ),
      series('db', point({ mem_used_mb: 200, net_rx_kbps: 4000, net_tx_kbps: 100 })),
    ])

    expect(memMax).toBe(300)
    expect(netMax).toBe(9)
  })

  it.each([
    ['receive', 5000, 100],
    ['send', 100, 5000],
  ])('takes the network maximum from %s when that is the higher direction', (_name, rx, tx) => {
    const { netMax } = processContainerData([
      series('web', point({ net_rx_kbps: rx, net_tx_kbps: tx })),
    ])
    expect(netMax).toBe(5)
  })

  it('ignores missing figures in the maxima', () => {
    const { memMax, netMax } = processContainerData([
      series('web', point({ mem_used_mb: null, net_rx_kbps: null, net_tx_kbps: null })),
    ])

    expect([memMax, netMax]).toEqual([0, 0])
  })

  it('gives each container a color in the order the containers come, from the shared palette', () => {
    const { colors: assigned } = processContainerData([
      series('web', point()),
      series('db', point()),
      series('cache', point()),
    ])

    expect(assigned).toEqual([
      { name: 'web', color: colors[0] },
      { name: 'db', color: colors[1] },
      { name: 'cache', color: colors[2] },
    ])
  })

  it('starts the palette again after the twentieth container', () => {
    const containers = Array.from({ length: 21 }, (_, index) => series(`c${index}`, point()))
    const { colors: assigned } = processContainerData(containers)

    expect(assigned).toHaveLength(21)
    expect(assigned[20]).toEqual({ name: 'c20', color: colors[0] })
  })

  it('names a container once however many points it has', () => {
    const { colors: assigned } = processContainerData([
      series(
        'web',
        point(),
        point({ ts: '2026-10-24T10:01:00Z' }),
        point({ ts: '2026-10-24T10:02:00Z' })
      ),
    ])

    expect(assigned).toHaveLength(1)
  })

  it('skips a series without points', () => {
    const { colors: assigned, data } = processContainerData([series('db'), series('web', point())])

    expect(assigned).toEqual([{ name: 'web', color: colors[0] }])
    expect(data).toHaveLength(1)
  })

  it('names each series by its label, whatever its points are named', () => {
    const { colors: assigned, data } = processContainerData([series('Demo / Web', point())])

    expect(assigned.map(each => each.name)).toEqual(['Demo / Web'])
    expect(data[0]).toMatchObject({ 'Demo / Web_cpu_pct': 12.5 })
  })
})

describe('workerMetricSummary', () => {
  it('shows memory and disk in GB to a tenth and the network in Mbps', () => {
    const minute = {
      ts: '2026-10-29T12:00:00+00:00',
      cpu_pct: 37.5,
      cpu_cores: 4,
      mem_used_mb: 1536,
      mem_total_mb: 3934,
      disk_used_gb: 12.34,
      disk_total_gb: 40,
      net_rx_kbps: 1234,
      net_tx_kbps: 56,
    } as WorkerMinute

    expect(workerMetricSummary(minute)).toEqual({
      cpu: 37.5,
      cores: 4,
      mem: 1.5,
      memTotal: 3.8,
      disk: 12.3,
      diskTotal: 40,
      netRx: 1.2,
      netTx: 0.1,
    })
  })

  it('has nothing to show without a recent minute', () => {
    expect(Object.values(workerMetricSummary(null))).toEqual(Array(8).fill(null))
  })
})

describe('hostChartData', () => {
  const minute = (overrides: Partial<MetricsPoint> = {}): MetricsPoint =>
    ({
      ts: '2026-12-14T09:00:00Z',
      cpu_pct: 23.5,
      mem_used_mb: 1536,
      mem_cached_mb: 512,
      disk_used_gb: 12.34,
      net_rx_kbps: 1234,
      net_tx_kbps: 56,
      load_avg_1m: 0.456,
      load_avg_5m: 0.4,
      load_avg_15m: 0.3,
      ...overrides,
    }) as MetricsPoint

  it('gives each minute its values, memory in GB and the network in Mbps, with tooltip text', () => {
    const [row] = hostChartData([minute()])

    expect(row).toMatchObject({
      date: new Date('2026-12-14T09:00:00Z'),
      cpu_pct: 23.5,
      cpu_pct_label: '23.5%',
      mem_used: 1.5,
      mem_used_label: '1.5 GB',
      mem_cached: 0.5,
      mem_cached_label: '0.5 GB',
      disk_gb: 12.3,
      disk_gb_label: '12.3 GB',
      net_rx: 1.2,
      net_rx_label: '1.2 Mbps',
      net_tx: 0.1,
      net_tx_label: '0.1 Mbps',
      load_1: 0.46,
      load_1_label: '0.46',
    })
  })

  it('keeps a missing value empty, with N/A as its tooltip text', () => {
    const [row] = hostChartData([
      minute({ cpu_pct: null, mem_used_mb: null, net_rx_kbps: null, load_avg_1m: null }),
    ])

    expect(row).toMatchObject({
      cpu_pct: null,
      cpu_pct_label: 'N/A',
      mem_used: null,
      mem_used_label: 'N/A',
      net_rx: null,
      net_rx_label: 'N/A',
      load_1: null,
      load_1_label: 'N/A',
    })
  })
})

describe('formatAxisValue', () => {
  it.each([
    [0, '0'],
    [0.05, '0.05'],
    [0.5, '0.5'],
    [1, '1'],
    [1.25, '1.25'],
    [9.999, '10'],
    [12.4, '12'],
    [3934, '3934'],
  ])('shows %s as %s', (value, shown) => {
    expect(formatAxisValue(value)).toBe(shown)
  })
})

describe('axisLabel', () => {
  it.each([
    [12.4, 'GB', '12 GB'],
    [0.05, 'Mbps', '0.05 Mbps'],
    [3, '', '3'],
  ])('labels %s with unit %j as %s', (value, unit, shown) => {
    expect(axisLabel(value, unit)).toBe(shown)
  })
})

describe('countTicks', () => {
  it.each([
    [10, [0, 5, 10]],
    [3, [0, 2, 3]],
    [2.4, [0, 2, 3]],
    [1, [0, 1]],
    [0.4, [0, 1]],
  ])('ticks a count axis up to %s at %j, in whole numbers each once', (max, ticks) => {
    expect(countTicks(max)).toEqual(ticks)
  })
})

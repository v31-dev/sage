import { colors, parseDate } from './utils'
import {
  type ContainerMetricsPoint,
  type MetricsPoint,
  type WorkerMetricSummary,
  type WorkerMinute,
} from '@/services/api'

// One minute of a chart: each series' value under its key and its tooltip text under `<key>_label`.
export interface ChartRow {
  date: Date
  [key: string]: number | Date | string | null
}

const tenths = (value: number) => Math.round(value * 10) / 10

// Metrics count memory in MiB; pages show it in GB, to one decimal, like disk.
export const mbToGb = (mb: number) => tenths(mb / 1024)

// A worker's newest minute of metrics as its pages show it: memory and disk in GB, network in Mbps; nothing while it has
// no recent minute.
export function workerMetricSummary(minute: WorkerMinute | null): WorkerMetricSummary {
  return {
    cpu: minute?.cpu_pct ?? null,
    cores: minute?.cpu_cores ?? null,
    mem: minute?.mem_used_mb == null ? null : mbToGb(minute.mem_used_mb),
    memTotal: minute?.mem_total_mb == null ? null : mbToGb(minute.mem_total_mb),
    disk: minute?.disk_used_gb == null ? null : tenths(minute.disk_used_gb),
    diskTotal: minute?.disk_total_gb ?? null,
    netRx: minute?.net_rx_kbps == null ? null : tenths(minute.net_rx_kbps / 1000),
    netTx: minute?.net_tx_kbps == null ? null : tenths(minute.net_tx_kbps / 1000),
  }
}

const hundredths = (value: number) => Math.round(value * 100) / 100

// An axis tick: whole from 10 up, else to two decimals at most, so small ranges (0.05 Mbps, 1.5 load) stay readable.
export function formatAxisValue(value: number): string {
  return Math.abs(value) >= 10 ? value.toFixed(0) : String(hundredths(value))
}

// A value axis label, with the chart's unit when it has one.
export const axisLabel = (value: number, unit: string) =>
  unit ? `${formatAxisValue(value)} ${unit}` : formatAxisValue(value)

// A count axis up to `max`, in whole numbers, since counts read badly on fractional ticks: 0, the middle and the top.
export function countTicks(max: number): number[] {
  const top = Math.ceil(max)
  return [...new Set([0, Math.ceil(top / 2), top])]
}

// The tooltip text of a value, `N/A` for a minute without it.
const shown = (value: number | null, unit = '') =>
  value === null ? 'N/A' : unit ? `${value} ${unit}` : `${value}`

// A host's minutes as chart rows: memory in GB, network in Mbps, load averages to two decimals.
export function hostChartData(points: MetricsPoint[]): ChartRow[] {
  return points.map(point => {
    const mem = point.mem_used_mb === null ? null : mbToGb(point.mem_used_mb)
    const cached = point.mem_cached_mb === null ? null : mbToGb(point.mem_cached_mb)
    const disk = point.disk_used_gb === null ? null : tenths(point.disk_used_gb)
    const netRx = point.net_rx_kbps === null ? null : tenths(point.net_rx_kbps / 1000)
    const netTx = point.net_tx_kbps === null ? null : tenths(point.net_tx_kbps / 1000)
    const load1 = point.load_avg_1m === null ? null : hundredths(point.load_avg_1m)
    const load5 = point.load_avg_5m === null ? null : hundredths(point.load_avg_5m)
    const load15 = point.load_avg_15m === null ? null : hundredths(point.load_avg_15m)
    return {
      date: parseDate(point.ts),
      cpu_pct: point.cpu_pct,
      cpu_pct_label: point.cpu_pct === null ? 'N/A' : `${point.cpu_pct}%`,
      mem_used: mem,
      mem_used_label: shown(mem, 'GB'),
      mem_cached: cached,
      mem_cached_label: shown(cached, 'GB'),
      disk_gb: disk,
      disk_gb_label: shown(disk, 'GB'),
      net_rx: netRx,
      net_rx_label: shown(netRx, 'Mbps'),
      net_tx: netTx,
      net_tx_label: shown(netTx, 'Mbps'),
      load_1: load1,
      load_1_label: shown(load1),
      load_5: load5,
      load_5_label: shown(load5),
      load_15: load15,
      load_15_label: shown(load15),
    }
  })
}

// Each series under its label, one record per minute with every series' values, and a colour for each label. Disk sizes
// differ widely between applications, so they are all in GB once the largest reaches one.
export function processContainerData(
  series: Array<{ label: string; points: ContainerMetricsPoint[] }>
) {
  const recordsByTimestamp = new Map<number, ChartRow>()
  const names = new Set<string>()
  let memMax = 0
  let netMax = 0
  let diskMax = 0
  const diskInGb = series.some(({ points }) =>
    points.some(point => (point.disk_used_mb ?? 0) >= 1024)
  )
  const diskUnit = diskInGb ? 'GB' : 'MB'

  for (const { label: name, points } of series) {
    if (points.length > 0) names.add(name)
    for (const point of points) {
      const date = parseDate(point.ts)
      const cpu = point.cpu_pct
      const mem = point.mem_used_mb
      const net_rx_mbps =
        point.net_rx_kbps !== null ? Math.round((point.net_rx_kbps / 1000) * 10) / 10 : null
      const net_tx_mbps =
        point.net_tx_kbps !== null ? Math.round((point.net_tx_kbps / 1000) * 10) / 10 : null

      const disk =
        point.disk_used_mb === null
          ? null
          : hundredths(diskInGb ? point.disk_used_mb / 1024 : point.disk_used_mb)

      const timestamp = date.getTime()
      let record = recordsByTimestamp.get(timestamp)

      if (!record) {
        record = { date }
        recordsByTimestamp.set(timestamp, record)
      }

      record[`${name}_cpu_pct`] = cpu
      record[`${name}_cpu_pct_label`] = cpu !== null ? `${cpu}%` : 'N/A'
      record[`${name}_mem_used_mb`] = mem
      record[`${name}_mem_used_mb_label`] = mem !== null ? `${mem} MB` : 'N/A'
      record[`${name}_net_rx`] = net_rx_mbps
      record[`${name}_net_rx_label`] = net_rx_mbps !== null ? `${net_rx_mbps} Mbps` : 'N/A'
      record[`${name}_net_tx`] = net_tx_mbps
      record[`${name}_net_tx_label`] = net_tx_mbps !== null ? `${net_tx_mbps} Mbps` : 'N/A'
      record[`${name}_disk`] = disk
      record[`${name}_disk_label`] = shown(disk, diskUnit)

      memMax = Math.max(memMax, mem ?? 0)
      netMax = Math.max(netMax, net_rx_mbps ?? 0, net_tx_mbps ?? 0)
      diskMax = Math.max(diskMax, disk ?? 0)
    }
  }

  const data = Array.from(recordsByTimestamp.values())

  const containerColors = Array.from(names).map((name, index) => {
    const color = colors[index % colors.length]!
    return { name, color }
  })

  return { data, memMax, netMax, diskMax, diskUnit, colors: containerColors }
}

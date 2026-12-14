import { colors } from './utils'
import {
  type ContainerMetricsPoint,
  type WorkerMetricSummary,
  type WorkerMinute,
} from '@/services/api'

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

// Each series under its label, one record per minute with every series' values, and a colour for each label.
export function processContainerData(
  series: Array<{ label: string; points: ContainerMetricsPoint[] }>
) {
  const recordsByTimestamp = new Map<
    number,
    { date: Date; [key: string]: number | Date | string | null }
  >()
  const names = new Set<string>()
  let memMax = 0
  let netMax = 0

  for (const { label: name, points } of series) {
    if (points.length > 0) names.add(name)
    for (const point of points) {
      const date = new Date(point.ts)
      const cpu = point.cpu_pct
      const mem = point.mem_used_mb
      const net_rx_mbps =
        point.net_rx_kbps !== null ? Math.round((point.net_rx_kbps / 1000) * 10) / 10 : null
      const net_tx_mbps =
        point.net_tx_kbps !== null ? Math.round((point.net_tx_kbps / 1000) * 10) / 10 : null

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

      memMax = Math.max(memMax, mem ?? 0)
      netMax = Math.max(netMax, net_rx_mbps ?? 0, net_tx_mbps ?? 0)
    }
  }

  const data = Array.from(recordsByTimestamp.values())

  const containerColors = Array.from(names).map((name, index) => {
    const color = colors[index % colors.length]!
    return { name, color }
  })

  return { data, memMax, netMax, colors: containerColors }
}

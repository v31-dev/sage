<script setup lang="ts">
import { computed, ref } from 'vue'
import ContainerCharts from '@/components/ContainerCharts.vue'
import MetricChart from '@/components/MetricChart.vue'
import MetricsHeader from '@/components/MetricsHeader.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import { usePolling } from '@/composables/usePolling'
import { hostChartData, mbToGb } from '@/lib/metrics'
import { CHART_COLORS } from '@/lib/tone'
import {
  fetchWorkerMetrics,
  METRICS_POLL_MS,
  type MetricsPeriod,
  type WorkerMetricsResponse,
} from '@/services/api'

// A machine's metrics page (the manager's on System, a worker's on its Metrics): the host, then its containers.
const props = defineProps<{ hostname: string }>()

const period = ref<MetricsPeriod>('1h')

const {
  data,
  loading: isLoading,
  error: loadError,
} = usePolling<WorkerMetricsResponse>({
  load: () => fetchWorkerMetrics(props.hostname, period.value),
  intervalMs: METRICS_POLL_MS,
  deps: [() => props.hostname, period],
  errorMessage: 'Failed to load metrics',
})

const rows = computed(() => hostChartData(data.value?.host ?? []))
const meta = computed(() => data.value?.meta)
const summary = computed(() =>
  meta.value
    ? `${meta.value.ip} • ${meta.value.cpu_cores} cores • ${mbToGb(meta.value.mem_total_mb)} GB RAM • ${meta.value.disk_total_gb} GB Disk`
    : undefined
)
const hasLoad = computed(() =>
  rows.value.some(row => row.load_1 !== null || row.load_5 !== null || row.load_15 !== null)
)
const networkMax = computed(() =>
  Math.max(...rows.value.map(row => Math.max(Number(row.net_rx ?? 0), Number(row.net_tx ?? 0))), 1)
)
const hasContainers = computed(() =>
  (data.value?.containers ?? []).some(container => container.points.length > 0)
)
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading metrics..." />
    <PageState
      v-else-if="loadError && !data?.host.length"
      kind="error"
      title="Failed to load metrics"
      :description="loadError"
    />

    <div v-else class="space-y-6">
      <MetricsHeader v-model:period="period" :title="props.hostname" :description="summary" />

      <template v-if="data?.host.length">
        <section class="space-y-4" data-host-charts>
          <SectionTitle title="Host" :size="5" />
          <div class="grid grid-cols-1 gap-4">
            <MetricChart
              title="CPU Usage"
              :data="rows"
              :yMax="100"
              unit="%"
              :series="[
                {
                  key: 'cpu_pct',
                  tooltip_label: 'cpu_pct_label',
                  name: 'CPU',
                  color: CHART_COLORS.cpu,
                },
              ]"
            />
            <MetricChart
              title="Memory Usage"
              :data="rows"
              :yMax="meta ? mbToGb(meta.mem_total_mb) : undefined"
              unit="GB"
              :series="[
                {
                  key: 'mem_cached',
                  tooltip_label: 'mem_cached_label',
                  name: 'Cached',
                  color: CHART_COLORS.memoryCached,
                },
                {
                  key: 'mem_used',
                  tooltip_label: 'mem_used_label',
                  name: 'Used',
                  color: CHART_COLORS.memoryUsed,
                },
              ]"
            />
            <MetricChart
              v-if="hasLoad"
              title="Load Average"
              :data="rows"
              :yMax="meta?.cpu_cores"
              unit=""
              :series="[
                {
                  key: 'load_1',
                  tooltip_label: 'load_1_label',
                  name: '1min',
                  color: CHART_COLORS.load1m,
                },
                {
                  key: 'load_5',
                  tooltip_label: 'load_5_label',
                  name: '5min',
                  color: CHART_COLORS.load5m,
                },
                {
                  key: 'load_15',
                  tooltip_label: 'load_15_label',
                  name: '15min',
                  color: CHART_COLORS.load15m,
                },
              ]"
            />
            <MetricChart
              title="Network"
              :data="rows"
              :yMax="networkMax"
              unit="Mbps"
              :series="[
                {
                  key: 'net_rx',
                  tooltip_label: 'net_rx_label',
                  name: 'Download',
                  color: CHART_COLORS.networkRx,
                },
                {
                  key: 'net_tx',
                  tooltip_label: 'net_tx_label',
                  name: 'Upload',
                  color: CHART_COLORS.networkTx,
                },
              ]"
            />
            <MetricChart
              title="Disk Usage"
              :data="rows"
              :yMax="meta?.disk_total_gb"
              unit="GB"
              :series="[
                {
                  key: 'disk_gb',
                  tooltip_label: 'disk_gb_label',
                  name: 'Used',
                  color: CHART_COLORS.disk,
                },
              ]"
            />
          </div>
        </section>

        <section v-if="hasContainers" class="space-y-4" data-container-charts>
          <SectionTitle title="Containers" :size="5" />
          <ContainerCharts :series="data.containers" />
        </section>
      </template>

      <PageState v-else kind="empty" title="No metrics collected yet" />
    </div>
  </PageShell>
</template>

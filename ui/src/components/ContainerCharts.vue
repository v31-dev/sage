<script setup lang="ts">
import { computed } from 'vue'
import MetricChart from '@/components/MetricChart.vue'
import { processContainerData } from '@/lib/metrics'
import type { ContainerMetricsPoint } from '@/services/api'

// CPU, memory and network of each container, one line per container under its label.
const props = defineProps<{ series: Array<{ label: string; points: ContainerMetricsPoint[] }> }>()

const charts = computed(() => processContainerData(props.series))
const seriesOf = (suffix: string, name = (label: string) => label) =>
  charts.value.colors.map(({ name: label, color }) => ({
    key: `${label}_${suffix}`,
    tooltip_label: `${label}_${suffix}_label`,
    name: name(label),
    color,
  }))
</script>

<template>
  <div class="grid grid-cols-1 gap-4">
    <MetricChart
      title="CPU Usage"
      type="line"
      :data="charts.data"
      :yMax="100"
      unit="%"
      :series="seriesOf('cpu_pct')"
    />
    <MetricChart
      title="Memory Usage"
      type="line"
      :data="charts.data"
      :yMax="charts.memMax"
      unit="MB"
      :series="seriesOf('mem_used_mb')"
    />
    <MetricChart
      title="Network"
      type="line"
      :data="charts.data"
      :yMax="charts.netMax"
      unit="Mbps"
      :series="[
        ...seriesOf('net_rx', label => `${label} Download`),
        ...seriesOf('net_tx', label => `${label} Upload`),
      ]"
    />
  </div>
</template>

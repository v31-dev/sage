<script setup lang="ts">
import { ref, computed } from 'vue'
import { useRoute } from 'vue-router'
import ContainerCharts from '@/components/ContainerCharts.vue'
import MetricsHeader from '@/components/MetricsHeader.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import { usePolling } from '@/composables/usePolling'
import {
  fetchApplicationMetrics,
  METRICS_POLL_MS,
  type ContainerMetricsPoint,
  type MetricsPeriod,
} from '@/services/api'

const route = useRoute()
const projectName = computed(() => String(route.params.projectId))
const appName = computed(() => String(route.params.appId))

const period = ref<MetricsPeriod>('1h')

// Each container's series, by its worker.
const {
  data: rawData,
  loading: isLoading,
  error: loadError,
} = usePolling<
  Array<{ label: string; points: ContainerMetricsPoint[]; memLimitBytes: number | null }>
>({
  load: async () =>
    (await fetchApplicationMetrics(projectName.value, appName.value, period.value)).map(
      container => ({
        label: container.hostname,
        points: container.metrics,
        memLimitBytes: container.mem_limit_bytes,
      })
    ),
  intervalMs: METRICS_POLL_MS,
  deps: [projectName, appName, period],
  errorMessage: 'Failed to load metrics',
})

const data = computed(() => rawData.value ?? [])
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading metrics..." />
    <PageState
      v-else-if="loadError && data.length === 0"
      kind="error"
      title="Failed to load metrics"
      :description="loadError"
    />

    <div v-else class="space-y-6">
      <MetricsHeader v-model:period="period" :title="appName" />
      <ContainerCharts :series="data" />
    </div>
  </PageShell>
</template>

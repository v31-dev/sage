<script setup lang="ts">
import { computed } from 'vue'
import { Server } from 'lucide-vue-next'
import { Card, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import MetricChart from '@/components/MetricChart.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import { usePolling } from '@/composables/usePolling'
import { CHART_COLORS } from '@/lib/tone'
import { parseDate } from '@/lib/utils'
import { fetchHomeSummary, type HomeSummary } from '@/services/api'
import { useAppStore } from '@/stores/app'
import NoticesCard from './NoticesCard.vue'
import SummaryCards from './SummaryCards.vue'

const HOUR_MS = 3_600_000

const appStore = useAppStore()
const {
  data: summary,
  loading: isLoading,
  error: loadError,
  refresh,
} = usePolling<HomeSummary>({
  load: fetchHomeSummary,
  intervalMs: 60_000,
  errorMessage: 'Failed to load home summary',
})

const timelineSeries = [
  { key: 'errors', tooltip_label: 'errors_label', name: 'Errors', color: CHART_COLORS.error },
  {
    key: 'warnings',
    tooltip_label: 'warnings_label',
    name: 'Warnings',
    color: CHART_COLORS.warning,
  },
]

const events = computed(() => summary.value?.notices.events ?? [])

// Clock-aligned local hour buckets, oldest first, empty hours included.
const timelineData = computed(() => {
  const now = new Date()
  const latestHour = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
    now.getHours()
  ).getTime()

  const buckets = new Map<number, { errors: number; warnings: number }>()
  for (let i = 23; i >= 0; i--) {
    buckets.set(latestHour - i * HOUR_MS, { errors: 0, warnings: 0 })
  }

  for (const event of events.value) {
    const ts = parseDate(event.created_at)
    const bucket = buckets.get(
      new Date(ts.getFullYear(), ts.getMonth(), ts.getDate(), ts.getHours()).getTime()
    )
    if (!bucket) continue
    if (event.type === 'error') bucket.errors += 1
    else if (event.type === 'warning') bucket.warnings += 1
  }

  return [...buckets.entries()].map(([hour, counts]) => ({
    date: new Date(hour),
    errors: counts.errors,
    errors_label: String(counts.errors),
    warnings: counts.warnings,
    warnings_label: String(counts.warnings),
  }))
})

const timelineMax = computed(() =>
  Math.max(1, ...timelineData.value.map(point => point.errors + point.warnings))
)
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading system overview..." />

    <PageState
      v-else-if="loadError && !summary"
      kind="error"
      title="Failed to load home summary"
      :description="loadError"
      action-label="Retry"
      @action="refresh"
    />

    <PageState v-else-if="!summary" kind="empty" title="No system summary available" />

    <div v-else class="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle class="text-2xl sm:text-3xl">System overview</CardTitle>
          <CardDescription>
            <div class="flex items-center gap-2 text-sm text-muted-foreground">
              <Server class="size-4" />
              <span>{{ appStore.info?.name ?? 'manager' }}</span>
              <span v-if="appStore.info?.ip">• {{ appStore.info.ip }}</span>
            </div>
          </CardDescription>
        </CardHeader>
      </Card>

      <SummaryCards :summary="summary" />

      <MetricChart
        title="Errors &amp; warnings per hour (last 24h)"
        type="bar"
        unit=""
        height="200px"
        :data="timelineData"
        :series="timelineSeries"
        :y-max="timelineMax"
      />

      <NoticesCard :notices="summary.notices" />
    </div>
  </PageShell>
</template>

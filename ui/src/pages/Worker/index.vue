<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { useWatchedState } from '@/composables/useWatchedState'

import {
  fetchWorker as fetchWorkerByHostname,
  fetchWorkerMetrics,
  type Worker,
  type WorkerMetricsResponse,
} from '@/services/api'
import SectionTitle from '@/components/SectionTitle.vue'
import WorkerContainerCard from './WorkerContainerCard.vue'
import WorkerHeader from './WorkerHeader.vue'

const route = useRoute()
const router = useRouter()
const hostname = computed(() => String(route.params.hostname))

const workerMetrics = ref<WorkerMetricsResponse | null>(null)
const metricsLoading = ref(false)
const metricsError = ref('')
let metricsGen = 0

async function loadMetrics(host: string) {
  const current = ++metricsGen
  metricsLoading.value = true
  metricsError.value = ''
  try {
    const next = await fetchWorkerMetrics(host, '1m')
    if (current !== metricsGen) return
    workerMetrics.value = next
  } catch (err) {
    if (current !== metricsGen) return
    console.error('Failed to load worker:', err)
    metricsError.value = err instanceof Error ? err.message : 'Failed to load worker'
  } finally {
    if (current === metricsGen) metricsLoading.value = false
  }
}

const {
  data: worker,
  loading: workerLoading,
  error: workerError,
  notFound: isNotFound,
  refresh: loadWorkerStatus,
} = useWatchedState<Worker>({
  topic: () => `worker:${hostname.value}`,
  load: () => fetchWorkerByHostname(hostname.value),
  trackNotFound: true,
  errorMessage: 'Failed to load worker',
  onState: (_next, firstLoad) => {
    if (firstLoad) void loadMetrics(hostname.value)
  },
  onNotFound: () => {
    metricsGen++
    workerMetrics.value = null
    metricsError.value = ''
    metricsLoading.value = false
  },
  onError: err => console.error('Failed to load worker:', err),
})

watch(hostname, () => {
  metricsGen++
  workerMetrics.value = null
  metricsError.value = ''
  metricsLoading.value = false
})

const isLoading = computed(() => workerLoading.value || (!!worker.value && metricsLoading.value))
const loadError = computed(() => workerError.value || metricsError.value)

function goBack() {
  router.push('/workers')
}
</script>

<template>
  <main class="flex-1 px-4 py-8 relative">
    <div class="mx-auto space-y-6 max-w-7xl">
      <div v-if="isLoading" class="absolute inset-0 z-50 flex items-center justify-center">
        <div class="flex flex-col items-center gap-4">
          <Spinner />
          <p class="text-sm text-muted-foreground">Loading worker...</p>
        </div>
      </div>

      <Card v-else-if="loadError">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="mb-4 text-lg text-muted-foreground">Failed to load worker</p>
          <p class="text-sm text-muted-foreground">{{ loadError }}</p>
        </CardContent>
      </Card>

      <div v-else-if="worker && workerMetrics" class="space-y-6">
        <WorkerHeader
          :worker="worker"
          :workerMetrics="workerMetrics"
          :loadWorkerStatus="loadWorkerStatus"
        />

        <div class="space-y-4">
          <div class="flex items-center justify-between">
            <SectionTitle title="Application Containers" :size="4" />
          </div>

          <div v-if="worker.containers.length === 0" class="flex items-center justify-center py-8">
            <Card class="w-full">
              <CardContent class="flex flex-col items-center justify-center py-12">
                <p class="text-muted-foreground text-lg">No containers</p>
              </CardContent>
            </Card>
          </div>

          <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
            <WorkerContainerCard
              v-for="container in worker.containers"
              :key="container.id"
              :container="container"
              :worker="worker"
              :loadWorkerStatus="loadWorkerStatus"
            />
          </div>
        </div>
      </div>

      <Card v-else-if="isNotFound">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="mb-4 text-lg text-muted-foreground">Worker {{ hostname }} not found</p>
          <Button size="sm" variant="outline" @click="goBack"> Back to Workers </Button>
        </CardContent>
      </Card>
    </div>
  </main>
</template>

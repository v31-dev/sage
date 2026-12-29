<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import { useWatchedState } from '@/composables/useWatchedState'
import { fetchWorker as fetchWorkerByHostname, type Worker } from '@/services/api'
import WorkerContainerCard from './WorkerContainerCard.vue'
import WorkerHeader from './WorkerHeader.vue'
import WorkerKeptData from './WorkerKeptData.vue'
import WorkerRegistryCard from './WorkerRegistryCard.vue'
import WorkerStackCard from './WorkerStackCard.vue'

const route = useRoute()
const hostname = computed(() => String(route.params.hostname))

const {
  data: worker,
  loading: isLoading,
  error: loadError,
  notFound: isNotFound,
  refresh: loadWorkerStatus,
} = useWatchedState<Worker>({
  topic: () => `worker:${hostname.value}`,
  load: () => fetchWorkerByHostname(hostname.value),
  trackNotFound: true,
  errorMessage: 'Failed to load worker',
  onError: err => console.error('Failed to load worker:', err),
})
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading worker..." />

    <PageState
      v-else-if="loadError"
      kind="error"
      title="Failed to load worker"
      :description="loadError"
    />

    <PageState
      v-else-if="isNotFound"
      kind="notFound"
      :title="`Worker ${hostname} not found`"
      action-label="Back to Workers"
      action-to="/workers"
    />

    <div v-else-if="worker" class="space-y-6">
      <WorkerHeader :worker="worker" :loadWorkerStatus="loadWorkerStatus" />

      <WorkerRegistryCard
        v-if="worker.builds && worker.registry"
        :worker="worker"
        :registry="worker.registry"
        :loadWorkerStatus="loadWorkerStatus"
      />

      <WorkerStackCard :worker="worker" />

      <section class="space-y-4">
        <div class="flex items-center justify-between">
          <SectionTitle title="Application Containers" :size="4" />
        </div>

        <p v-if="worker.containers.length === 0" class="text-sm text-muted-foreground">
          No application containers on this worker.
        </p>

        <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          <WorkerContainerCard
            v-for="container in worker.containers"
            :key="container.id"
            :container="container"
            :worker="worker"
            :loadWorkerStatus="loadWorkerStatus"
          />
        </div>
      </section>

      <WorkerKeptData
        v-if="worker.kept_folders?.length"
        :worker="worker"
        :folders="worker.kept_folders"
        :loadWorkerStatus="loadWorkerStatus"
      />
    </div>
  </PageShell>
</template>

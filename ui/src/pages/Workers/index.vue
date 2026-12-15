<script setup lang="ts">
import { computed } from 'vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import { useAppStore } from '@/stores/app'
import AddWorkerButton from './AddWorkerButton.vue'
import WorkerCard from './WorkerCard.vue'

// The workers are the app store's: it follows the manager's `workers` topic for the whole app, and each worker
// carries its newest minute of metrics.
const appStore = useAppStore()
const workers = computed(() => appStore.workers ?? [])
const isLoading = computed(() => appStore.workers === null && !appStore.workersError)
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading workers..." />

    <div v-else class="space-y-6">
      <div class="grid sm:flex sm:justify-end" data-page-actions>
        <AddWorkerButton />
      </div>

      <PageState
        v-if="appStore.workersError"
        kind="error"
        title="Failed to load workers"
        :description="appStore.workersError"
      />

      <PageState
        v-else-if="workers.length === 0"
        kind="empty"
        title="No workers found"
        description="Add a machine of your tailnet to get started."
      />

      <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
        <WorkerCard v-for="worker in workers" :key="worker.hostname" :worker="worker" />
      </div>
    </div>
  </PageShell>
</template>

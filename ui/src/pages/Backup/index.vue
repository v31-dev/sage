<script setup lang="ts">
import { computed } from 'vue'
import { useWatchedState } from '@/composables/useWatchedState'

import BackupsItem from './BackupsItem.vue'
import { fetchBackups, fetchBackupStatus, type Backup, type BackupStatus } from '@/services/api'
import CreateBackupButton from './CreateBackupButton.vue'
import BackupsMenu from './BackupsMenu.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'

// Newest first, loaded from its route and then pushed by the manager each time a backup is written.
const {
  data,
  loading: isLoading,
  error: loadError,
  refresh: loadBackups,
} = useWatchedState<Backup[]>({
  topic: 'backups',
  load: fetchBackups,
  errorMessage: 'Failed to load backups',
})

const backups = computed(() => data.value ?? [])

// What runs now, wherever it was started, for Create Backup and the ⋯ menu; until it loads, nothing shows as running.
const { data: status } = useWatchedState<BackupStatus>({
  topic: 'backup-status',
  load: fetchBackupStatus,
  onError: err => console.error('Error checking backup status:', err),
})
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading backups..." />

    <PageState
      v-else-if="loadError"
      kind="error"
      title="Failed to load backups"
      :description="loadError"
    />

    <div v-else class="space-y-6">
      <div
        class="grid grid-cols-[1fr_auto] items-center gap-2 sm:flex sm:justify-end"
        data-page-actions
      >
        <CreateBackupButton :status="status" />
        <BackupsMenu :status="status" />
      </div>

      <p class="text-sm text-muted-foreground">
        Taken every 3 hours if something changed. Kept for 14 days, yours for 60; the newest 3
        always stay.
      </p>
      <p v-if="status?.configured === false" class="text-sm text-muted-foreground" data-recover>
        Lost your previous Sage? Restore its newest backup, from S3 or with Look on workers in the ⋯
        menu.
      </p>

      <PageState
        v-if="backups.length === 0"
        kind="empty"
        title="No backups listed"
        description="Create one, or discover the ones already in S3."
      />

      <!-- Backups List -->
      <div v-else class="space-y-2">
        <BackupsItem
          v-for="backup in backups"
          :key="backup.id"
          :backup="backup"
          :loadBackups="loadBackups"
          :recovering="status?.configured !== true"
        />
      </div>
    </div>
  </PageShell>
</template>

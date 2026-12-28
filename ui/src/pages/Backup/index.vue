<script setup lang="ts">
import { computed, ref } from 'vue'
import { useWatchedState } from '@/composables/useWatchedState'

import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import BackupsItem from './BackupsItem.vue'
import {
  fetchBackups,
  fetchUnknownBackups,
  fetchBackupStatus,
  type BackupStatus,
} from '@/services/api'
import CreateBackupButton from './CreateBackupButton.vue'
import BackupsMenu from './BackupsMenu.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'

// Newest first, loaded from its route and then pushed by the manager each time a backup is written.
const platform = useWatchedState({
  topic: 'backups',
  load: fetchBackups,
  errorMessage: 'Failed to load backups',
})
const unknown = useWatchedState({
  topic: 'unknown-backups',
  load: fetchUnknownBackups,
  errorMessage: 'Failed to load backups',
})
const view = ref('platform')
const isPlatform = computed(() => view.value === 'platform')
const current = computed(() => (isPlatform.value ? platform : unknown))
const backups = computed(() => current.value.data.value ?? [])
const count = computed(() => unknown.data.value?.length)

// What runs now, wherever it was started, for Create Backup and the ⋯ menu; until it loads, nothing shows as running.
const { data: status } = useWatchedState<BackupStatus>({
  topic: 'backup-status',
  load: fetchBackupStatus,
  onError: err => console.error('Error checking backup status:', err),
})
</script>

<template>
  <PageShell>
    <div class="flex flex-wrap items-center justify-between gap-3">
      <ToggleGroup
        type="single"
        variant="outline"
        size="sm"
        aria-label="Backup type"
        :model-value="view"
        @update:model-value="
          value => {
            if (value === 'platform' || value === 'unknown') view = value
          }
        "
      >
        <ToggleGroupItem value="platform">Platform</ToggleGroupItem>
        <ToggleGroupItem value="unknown" data-unknown
          >Unknown volumes{{ count == null ? '' : ` (${count})` }}</ToggleGroupItem
        >
      </ToggleGroup>
      <div
        class="ml-auto flex items-center gap-2"
        :class="{ 'max-sm:grid max-sm:w-full max-sm:grid-cols-[1fr_auto]': isPlatform }"
        data-page-actions
      >
        <CreateBackupButton v-if="isPlatform" :status="status" />
        <BackupsMenu :status="status" />
      </div>
    </div>
    <PageState v-if="current.loading.value" kind="loading" title="Loading backups..." />
    <PageState
      v-else-if="current.error.value"
      kind="error"
      title="Failed to load backups"
      :description="current.error.value"
    />
    <div v-else class="space-y-6">
      <p v-if="!isPlatform" class="text-sm text-muted-foreground">
        Backups of volumes no longer configured in Sage. To restore one, open Restore on the
        destination volume and pick it there.
      </p>
      <p v-else class="text-sm text-muted-foreground">
        Taken every 3 hours if something changed. Kept for 14 days, yours for 60. The newest 3
        usable backups stay until deleted.
      </p>
      <p
        v-if="isPlatform && status?.configured === false"
        class="text-sm text-muted-foreground"
        data-recover
      >
        Lost your previous Sage? Restore its newest backup, from S3 or with Look on workers in the ⋯
        menu.
      </p>

      <PageState
        v-if="backups.length === 0"
        kind="empty"
        :title="isPlatform ? 'No backups listed' : 'No unknown volumes'"
        :description="
          isPlatform
            ? 'Create one, or discover the ones already in S3.'
            : 'Discover backups to check the configured S3 store.'
        "
      />

      <!-- Backups List -->
      <div v-else class="space-y-2">
        <BackupsItem
          v-for="backup in backups"
          :key="backup.id"
          :backup="backup"
          :loadBackups="current.refresh"
          :recovering="status?.configured !== true"
        />
      </div>
    </div>
  </PageShell>
</template>

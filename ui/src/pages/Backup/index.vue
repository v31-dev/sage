<script setup lang="ts">
import { computed } from 'vue'
import { toast } from 'vue-sonner'
import { Card, CardContent } from '@/components/ui/card'
import { useWatchedState } from '@/composables/useWatchedState'

import BackupsItem from './BackupsItem.vue'
import { fetchBackups, type Backup } from '@/services/api'
import CreateBackupButton from './CreateBackupButton.vue'
import DiscoverBackupsButton from './DiscoverBackupsButton.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import SectionTitle from '@/components/SectionTitle.vue'

// Newest first, loaded from its route and then pushed by the manager each time a backup is written.
const {
  data,
  loading: isLoading,
  refresh: loadBackups,
} = useWatchedState<Backup[]>({
  topic: 'backups',
  load: fetchBackups,
  errorMessage: 'Failed to load backups',
  onError: () => toast.error('Failed to load backups'),
})

const backups = computed(() => data.value ?? [])
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading backups..." />

    <div v-else class="space-y-6">
      <!-- Header Card -->
      <Card>
        <CardContent class="flex flex-wrap justify-between items-center gap-2">
          <SectionTitle title="Available Backups" :size="4" />
          <div class="flex flex-wrap gap-2">
            <DiscoverBackupsButton />
            <CreateBackupButton />
          </div>
        </CardContent>
      </Card>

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
        />
      </div>
    </div>
  </PageShell>
</template>

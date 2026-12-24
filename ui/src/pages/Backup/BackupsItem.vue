<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArchiveRestore, Download } from '@lucide/vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { DropdownMenuItem } from '@/components/ui/dropdown-menu'
import BackupRow from '@/components/BackupRow.vue'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import { formatDate } from '@/lib/utils'
import {
  type Backup,
  backupBusyReason,
  deleteBackup,
  downloadBackup,
  restoreBackup,
  updateBackupNote,
} from '@/services/api'
import { useAppStore } from '@/stores/app'

// A platform backup: Download at hand, Restore (which replaces the whole configuration) in its menu.
const props = defineProps<{
  backup: Backup
  loadBackups: () => Promise<void>
}>()

const appStore = useAppStore()
const restoreOpen = ref(false)
const restoreRefusal = computed(() => {
  if (appStore.changesRefusal) return appStore.changesRefusal
  const backup = props.backup
  return (
    backupBusyReason(backup) ??
    (backup.status === 'succeeded'
      ? backup.restore_refusal
      : 'Only completed backups can be restored.')
  )
})

const details = computed(() =>
  [
    props.backup.automatic ? 'Scheduled' : 'On request',
    props.backup.release && `Sage ${props.backup.release}`,
  ]
    .filter(Boolean)
    .join(' · ')
)

async function onClickDownload() {
  try {
    await downloadBackup(props.backup.id)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to download backup')
  }
}

async function onSaveNote(note: string | null) {
  await updateBackupNote(props.backup.id, note)
  await props.loadBackups()
}

async function onConfirmDelete() {
  try {
    const { task_id } = await deleteBackup(props.backup.id)
    toast.success(task_id ? 'Deleting the backup' : 'Backup deleted')
    await props.loadBackups()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to delete backup')
  }
}

async function onConfirmRestore() {
  const before = appStore.infoVersion
  try {
    await restoreBackup(props.backup.id)
    toast.success('Restoring the backup')
    appStore.setState('restoring', before)
    await appStore.refresh()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to restore backup')
  }
}
</script>

<template>
  <BackupRow
    :backup="props.backup"
    :details="details"
    delete-description="Platform backup"
    :on-delete="onConfirmDelete"
    :on-save-note="onSaveNote"
  >
    <template #notice>
      <p
        v-if="props.backup.restore_refusal"
        class="text-sm text-muted-foreground"
        data-restore-refusal
      >
        {{ props.backup.restore_refusal }}
      </p>
    </template>
    <template #action>
      <Button size="sm" variant="outline" @click="onClickDownload"><Download />Download</Button>
    </template>
    <template #danger>
      <DropdownMenuItem
        variant="destructive"
        :disabled="!!restoreRefusal"
        data-restore
        @select="restoreOpen = true"
      >
        <ArchiveRestore />
        <div>
          <div>Restore</div>
          <div v-if="restoreRefusal" class="text-xs text-muted-foreground">
            {{ restoreRefusal }}
          </div>
        </div>
      </DropdownMenuItem>
    </template>
  </BackupRow>

  <ConfirmationDialog
    v-model:open="restoreOpen"
    :title="`Restore backup ${formatDate(props.backup.created_at)}`"
    description="Restore platform backup"
    body="The configuration is replaced by this backup's and the history (events, notifications, tasks) starts empty; the S3 settings stay as they are. Containers are stopped and show an error until they are deployed again, and containers that aren't in the backup are removed from their workers with their volumes' data. The data of a volume that isn't in the backup is deleted when its container is next deployed. Workers that aren't in the backup are no longer managed; adding one again deletes the containers on it with their volumes' data. This can't be undone."
    confirm-text="Restore"
    :refusal="restoreRefusal"
    destructive
    :on-confirm="onConfirmRestore"
  />
</template>

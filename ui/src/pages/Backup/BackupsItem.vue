<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArchiveRestore, Download } from '@lucide/vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { DropdownMenuItem } from '@/components/ui/dropdown-menu'
import ActionButton from '@/components/ActionButton.vue'
import BackupRow from '@/components/BackupRow.vue'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import { backupDetails, backupHint, backupOrigin } from '@/lib/backups'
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

// Only platform backups offer Restore here. Volume restores start on the destination application. A copy found on a
// worker has Restore alone. While `recovering`, nothing is known to be configured here, so a restore takes over from a lost Sage.
const props = defineProps<{
  backup: Backup
  loadBackups: () => Promise<void>
  recovering?: boolean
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

const volume = computed(() => props.backup.type === 'application')
const worker = computed(() => !volume.value && props.backup.worker_hostname)
const restoreBody = computed(() => {
  const effects =
    "All containers stop until you deploy them again. Containers and volumes that aren't in this backup are no longer in Sage, but their data stays on the workers."
  if (!props.recovering && !worker.value) {
    return `Replaces the current configuration, which is backed up first. ${effects}`
  }
  const newer = worker.value ? '' : ' A worker may hold a newer backup: look there first.'
  return `Make sure the previous Sage is stopped for good: two at once can delete each other's data.${newer} ${effects}`
})

const details = computed(() => {
  if (volume.value) return backupDetails(props.backup, backupOrigin(props.backup))
  return backupDetails(
    props.backup,
    worker.value
      ? `On worker ${worker.value}`
      : props.backup.automatic
        ? 'Scheduled'
        : 'On request',
    props.backup.release && `Sage ${props.backup.release}`
  )
})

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
    await deleteBackup(props.backup.id)
    toast.success('Deleting the backup')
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
    :hint="volume ? backupHint(props.backup) : undefined"
    :delete-description="volume ? backupOrigin(props.backup) : 'Platform backup'"
    :action-only="!!worker"
    :on-delete="onConfirmDelete"
    :on-save-note="onSaveNote"
  >
    <template #notice>
      <p
        v-if="!volume && props.backup.status === 'succeeded' && props.backup.restore_refusal"
        class="text-sm text-muted-foreground"
        data-restore-refusal
      >
        {{ props.backup.restore_refusal }}
      </p>
    </template>
    <template #action>
      <ActionButton
        v-if="worker"
        variant="destructive"
        :disabled="!!restoreRefusal"
        :reason="restoreRefusal ?? undefined"
        data-restore
        @click="restoreOpen = true"
      >
        <ArchiveRestore />Restore
      </ActionButton>
      <Button v-else size="sm" variant="outline" @click="onClickDownload">
        <Download />Download
      </Button>
    </template>
    <template v-if="!volume" #danger>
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
    v-if="!volume"
    v-model:open="restoreOpen"
    :title="`Restore backup ${formatDate(props.backup.created_at)}`"
    description="Restore platform backup"
    :body="restoreBody"
    confirm-text="Restore"
    :refusal="restoreRefusal"
    destructive
    :on-confirm="onConfirmRestore"
  />
</template>

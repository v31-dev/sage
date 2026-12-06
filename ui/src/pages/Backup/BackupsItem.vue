<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  Item,
  ItemMedia,
  ItemContent,
  ItemTitle,
  ItemDescription,
  ItemActions,
} from '@/components/ui/item'
import { Collapsible, CollapsibleContent } from '@/components/ui/collapsible'
import { ArchiveRestore, Download, Pencil, Trash } from 'lucide-vue-next'
import { toast } from 'vue-sonner'

import { formatDate } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import BackupNoteEditor from '@/components/BackupNoteEditor.vue'
import BackupState from '@/components/BackupState.vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import {
  type Backup,
  deleteBackup,
  downloadBackup,
  restoreBackup,
  updateBackupNote,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { TONES } from '@/lib/tone'

interface Props {
  backup: Backup
  loadBackups: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})

const appStore = useAppStore()
const editingNote = ref(false)
const taken = computed(() => props.backup.status === 'succeeded')
const actionable = computed(() => props.backup.status !== 'running' && !props.backup.deleting)

watch(
  () => [props.backup.status, props.backup.deleting],
  () => {
    if (!taken.value || props.backup.deleting) editingNote.value = false
  }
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

async function onConfirmDeleteBackup(backupId: string) {
  try {
    const { task_id } = await deleteBackup(backupId)
    toast.success(task_id ? 'Deleting the backup' : 'Backup deleted')
    await props.loadBackups()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to delete backup')
  }
}

async function onConfirmRestoreBackup(backupId: string) {
  try {
    await restoreBackup(backupId)
    toast.success('Restoring the backup')
    appStore.setState('restoring')
    await appStore.refresh()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to restore backup')
  }
}
</script>

<template>
  <Collapsible :open="editingNote" asChild>
    <Item variant="outline" class="flex-wrap">
      <ItemMedia>
        <div :class="['size-8 rounded-full flex items-center justify-center', TONES.info.soft]">
          <ArchiveRestore class="size-4" />
        </div>
      </ItemMedia>
      <ItemContent>
        <ItemTitle>{{ formatDate(backup.created_at) }}</ItemTitle>
        <ItemDescription
          >{{ backup.automatic ? 'Scheduled' : 'On request' }}
          <template v-if="backup.release">· Sage {{ backup.release }}</template> ·
          {{ backup.s3_path }}</ItemDescription
        >
        <p v-if="backup.note" class="text-sm break-words" data-note>{{ backup.note }}</p>
        <BackupState :backup="backup" />
        <p v-if="backup.restore_refusal" class="text-sm text-muted-foreground" data-restore-refusal>
          {{ backup.restore_refusal }}
        </p>
      </ItemContent>
      <ItemActions v-if="actionable" class="gap-2">
        <Button
          v-if="taken"
          variant="outline"
          :disabled="backup.saving_note"
          :aria-expanded="editingNote"
          @click="editingNote = !editingNote"
        >
          <Pencil />Note
        </Button>
        <Button v-if="taken" variant="outline" @click="onClickDownload"
          ><Download />Download</Button
        >
        <ConfirmationButton
          v-if="taken"
          triggerText="Restore"
          :title="'Restore backup ' + formatDate(backup.created_at)"
          body="The configuration is replaced by this backup's and the history (events, notifications, tasks) starts empty; the S3 settings stay as they are. Containers are stopped and show an error until they are deployed again, and containers that aren't in the backup are removed from their workers with their volumes' data. This can't be undone."
          description="Restore Platform Backup"
          :icon="ArchiveRestore"
          destructive
          :disabled="backup.restore_refusal !== null"
          :onConfirm="() => onConfirmRestoreBackup(backup.id)"
        />
        <ConfirmationButton
          triggerText="Delete"
          :title="'Delete backup ' + formatDate(backup.created_at)"
          body="Are you sure you want to delete this backup? This action cannot be undone."
          description="Platform Backup"
          :icon="Trash"
          destructive
          :onConfirm="() => onConfirmDeleteBackup(backup.id)"
        />
      </ItemActions>
      <CollapsibleContent asChild>
        <BackupNoteEditor
          v-if="editingNote"
          :note="backup.note"
          :save="onSaveNote"
          @close="editingNote = false"
        />
      </CollapsibleContent>
    </Item>
  </Collapsible>
</template>

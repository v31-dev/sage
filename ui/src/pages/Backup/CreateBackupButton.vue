<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BACKUP_NOTE_MAX_LENGTH, createBackup, type BackupStatus } from '@/services/api'
import { Button } from '@/components/ui/button'
import { FieldError } from '@/components/ui/field'
import ActionButton from '@/components/ActionButton.vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Spinner } from '@/components/ui/spinner'
import { toast } from 'vue-sonner'
import { CloudBackup } from '@lucide/vue'
import { useAppStore } from '@/stores/app'

// `status` is the page's backup status; a backup shows as running from the click until the next status says otherwise.
const props = defineProps<{ status: BackupStatus | null }>()

const appStore = useAppStore()
const isOpen = ref(false)
const note = ref('')
const isSubmitting = ref(false)
const isBackupInProgress = ref(false)
const reason = computed(
  () => appStore.changesRefusal || (appStore.s3Configured ? undefined : 'S3 is not set up.')
)

watch(
  () => props.status,
  status => (isBackupInProgress.value = status?.platform_backup_in_progress ?? false),
  { immediate: true }
)

function openDialog() {
  note.value = ''
}

async function onSubmit() {
  if (isSubmitting.value || isBackupInProgress.value || reason.value) return
  isSubmitting.value = true
  isBackupInProgress.value = true
  const trimmed = note.value.trim()
  try {
    await createBackup(trimmed || undefined)
    isOpen.value = false
    note.value = ''
    toast.success('Creating a backup')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to create the backup')
    isBackupInProgress.value = false
  } finally {
    isSubmitting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <ActionButton
        size="default"
        :disabled="isBackupInProgress || !!reason"
        :reason="reason"
        @click="openDialog"
      >
        <CloudBackup />
        <Spinner v-if="isBackupInProgress" class="animate-spin" />
        Create Backup
      </ActionButton>
    </DialogTrigger>
    <DialogContent class="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>Create Backup</DialogTitle>
        <DialogDescription>
          Creates an encrypted backup of Sage's configuration in S3.
        </DialogDescription>
      </DialogHeader>
      <form class="space-y-4" @submit.prevent="onSubmit">
        <div class="space-y-2">
          <Label for="platform-backup-note">Note (optional)</Label>
          <Input
            id="platform-backup-note"
            v-model="note"
            :maxlength="BACKUP_NOTE_MAX_LENGTH"
            :disabled="isSubmitting || !!appStore.changesRefusal"
            placeholder="e.g. Before upgrading Sage"
            autofocus
          />
        </div>
        <FieldError v-if="!isSubmitting && reason">{{ reason }}</FieldError>
        <DialogFooter>
          <Button
            size="sm"
            type="button"
            variant="outline"
            :disabled="isSubmitting"
            @click="isOpen = false"
          >
            Cancel
          </Button>
          <Button
            size="sm"
            type="submit"
            :disabled="isSubmitting || isBackupInProgress || !!reason"
          >
            <Spinner v-if="isSubmitting" class="animate-spin" />
            <CloudBackup v-else />
            Create Backup
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
</template>

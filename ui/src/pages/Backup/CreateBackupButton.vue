<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
import { watchState } from '@/lib/updates'
import {
  BACKUP_NOTE_MAX_LENGTH,
  createBackup,
  fetchBackupStatus,
  type BackupStatus,
} from '@/services/api'
import { Button } from '@/components/ui/button'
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
import { CloudBackup } from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'

const appStore = useAppStore()
const isOpen = ref(false)
const note = ref('')
const isSubmitting = ref(false)
const isBackupInProgress = ref(false)
let stop: (() => void) | undefined

function showStatus(status: BackupStatus) {
  isBackupInProgress.value = status.platform_backup_in_progress
}

function openDialog() {
  note.value = ''
}

async function onSubmit() {
  isSubmitting.value = true
  isBackupInProgress.value = true
  const trimmed = note.value.trim()
  try {
    await createBackup(trimmed || undefined)
    isOpen.value = false
    note.value = ''
    toast.success('Creating a backup')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to initiate backup')
    isBackupInProgress.value = false
  } finally {
    isSubmitting.value = false
  }
}

onMounted(() => {
  const status = watchState('backup-status', fetchBackupStatus, showStatus)
  stop = status.stop
  status.first.catch(error => console.error('Error checking backup status:', error))
})

onUnmounted(() => stop?.())
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <Button :disabled="isBackupInProgress || !appStore.s3Configured" @click="openDialog">
        <CloudBackup />
        <Spinner v-if="isBackupInProgress" class="animate-spin" />
        Create Backup
      </Button>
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
            :disabled="isSubmitting"
            placeholder="e.g. Before upgrading Sage"
            autofocus
          />
        </div>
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
            :disabled="isSubmitting || isBackupInProgress || !appStore.s3Configured"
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

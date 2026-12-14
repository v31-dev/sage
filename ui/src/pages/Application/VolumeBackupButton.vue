<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { CloudBackup } from 'lucide-vue-next'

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
import {
  type Application,
  BACKUP_NOTE_MAX_LENGTH,
  backsUpLive,
  settledState,
  createVolumeBackup,
  refuses,
  type Volume,
} from '@/services/api'
import { useAppStore } from '@/stores/app'

// A backup of the volume to S3 from each of the application's containers, which must all have been deployed and be
// stopped, or all running for a volume with a backup command; the page is loaded again once they are queued.
const props = defineProps<{
  application: Application
  volume: Volume
  loadApplication: () => Promise<void>
}>()

const appStore = useAppStore()
const isOpen = ref(false)
const note = ref('')
const isRequesting = ref(false)

const disabled = computed(() => {
  const needed = backsUpLive(props.volume) ? 'running' : 'stopped'
  return (
    isRequesting.value ||
    !appStore.s3Configured ||
    props.application.containers.length === 0 ||
    props.application.containers.some(
      container =>
        container.target.record?.settled == null ||
        settledState(container.view) !== needed ||
        refuses(container, 'backup')
    )
  )
})

function openDialog() {
  note.value = ''
}

async function onSubmit() {
  isRequesting.value = true
  const trimmed = note.value.trim()
  try {
    await createVolumeBackup(
      props.application.project.name,
      props.application.name,
      props.volume.name,
      trimmed || undefined
    )
    isOpen.value = false
    note.value = ''
    toast.success(`Backing up volume ${props.volume.name}`)
    await props.loadApplication()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to back up the volume')
  } finally {
    isRequesting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <Button size="sm" class="flex-1" variant="outline" :disabled="disabled" @click="openDialog">
        <Spinner v-if="isRequesting" class="animate-spin" />
        <CloudBackup v-else />Backup
      </Button>
    </DialogTrigger>
    <DialogContent class="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>Back up {{ props.volume.name }}</DialogTitle>
        <DialogDescription>
          Creates a backup of this volume from each container of
          {{ props.application.label || props.application.name }}.
        </DialogDescription>
      </DialogHeader>
      <form class="space-y-4" @submit.prevent="onSubmit">
        <div class="space-y-2">
          <Label :for="`volume-backup-note-${props.volume.id}`">Note (optional)</Label>
          <Input
            :id="`volume-backup-note-${props.volume.id}`"
            v-model="note"
            :maxlength="BACKUP_NOTE_MAX_LENGTH"
            :disabled="isRequesting"
            placeholder="e.g. Before schema migration"
            autofocus
          />
        </div>
        <DialogFooter>
          <Button
            size="sm"
            type="button"
            variant="outline"
            :disabled="isRequesting"
            @click="isOpen = false"
          >
            Cancel
          </Button>
          <Button size="sm" type="submit" :disabled="disabled">
            <Spinner v-if="isRequesting" class="animate-spin" />
            <CloudBackup v-else />
            Back up
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
</template>

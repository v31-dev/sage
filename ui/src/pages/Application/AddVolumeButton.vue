<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Plus, Undo2 } from '@lucide/vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldSet,
  FieldError,
} from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'

import ActionButton from '@/components/ActionButton.vue'
import {
  addBackVolume,
  type Application,
  type BackupSchedule,
  createVolume,
  type KeptVolume,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import BackupScheduleField from './BackupScheduleField.vue'
import VolumeCommandFields from './VolumeCommandFields.vue'

interface Props {
  application: Application
  // The volume to add back, with the data still on its workers, rather than a new one.
  kept?: KeptVolume
  loadApplication: () => Promise<void>
}

const props = defineProps<Props>()
const appStore = useAppStore()

const isAddVolumeDialogOpen = ref(false)
const volume = ref({
  name: '',
  path: '',
  backup_schedule: null as BackupSchedule | null,
  backup_command: '',
  restore_command: '',
})
const addVolumeErrorMessage = ref('')
const isClickedAddVolumeConfirm = ref(false)
const refusal = computed(
  () => appStore.changesRefusal || (props.kept?.deleting ? 'This data is being deleted.' : '')
)
const readOnly = computed(() => isClickedAddVolumeConfirm.value || !!refusal.value)

function openAddVolumeDialog() {
  addVolumeErrorMessage.value = ''
  volume.value = {
    name: props.kept?.name ?? '',
    path: props.kept?.path ?? '',
    backup_schedule: null,
    backup_command: '',
    restore_command: '',
  }
  isAddVolumeDialogOpen.value = true
}

async function onClickAddVolumeConfirm() {
  if (readOnly.value) return
  addVolumeErrorMessage.value = ''

  if (!volume.value.name.trim()) {
    addVolumeErrorMessage.value = 'Please enter a volume name'
    return
  }

  if (!volume.value.path.trim()) {
    addVolumeErrorMessage.value = 'Please enter a volume path'
    return
  }

  try {
    isClickedAddVolumeConfirm.value = true
    const { project, name } = props.application
    const data = {
      ...volume.value,
      backup_command: volume.value.backup_command || null,
      restore_command: volume.value.restore_command || null,
    }
    if (props.kept) await addBackVolume(project.name, name, props.kept.id, data)
    else await createVolume(project.name, name, data)
    await props.loadApplication()
    isAddVolumeDialogOpen.value = false
    toast.success('Volume added successfully')
  } catch (err) {
    addVolumeErrorMessage.value = err instanceof Error ? err.message : 'Failed to add volume'
  } finally {
    isClickedAddVolumeConfirm.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isAddVolumeDialogOpen">
    <DialogTrigger asChild>
      <ActionButton
        v-if="props.kept"
        variant="outline"
        class="w-full"
        :disabled="props.kept.deleting"
        :reason="props.kept.deleting ? 'This data is being deleted.' : undefined"
        @click="openAddVolumeDialog"
      >
        <Undo2 />
        Add back
      </ActionButton>
      <Button v-else size="sm" class="gap-2" @click="openAddVolumeDialog">
        <Plus />
        Add Volume
      </Button>
    </DialogTrigger>
    <DialogContent class="sm:max-w-[400px]">
      <DialogHeader>
        <DialogTitle>{{ props.kept ? 'Add Back Volume' : 'Add Volume' }}</DialogTitle>
        <DialogDescription>
          {{ props.application.name }}
        </DialogDescription>
      </DialogHeader>
      <FieldSet :disabled="readOnly">
        <FieldGroup>
          <Field>
            <FieldLabel for="volume-name"> Name </FieldLabel>
            <Input id="volume-name" v-model="volume.name" placeholder="e.g. data" />
          </Field>
          <Field>
            <FieldLabel for="volume-path"> Path </FieldLabel>
            <Input id="volume-path" v-model="volume.path" placeholder="e.g. /var/lib/postgresql" />
            <FieldDescription v-if="props.kept">
              {{
                props.kept.path
                  ? 'Where it was mounted before.'
                  : "Sage doesn't know where it was mounted. If you only want to back it up, enter a path the application doesn't use, such as /kept/data."
              }}
            </FieldDescription>
          </Field>
          <BackupScheduleField
            id="volume-backup"
            v-model="volume.backup_schedule"
            :disabled="readOnly"
          />
          <VolumeCommandFields
            id="volume"
            v-model:backup-command="volume.backup_command"
            v-model:restore-command="volume.restore_command"
          />
          <Field v-if="!isClickedAddVolumeConfirm && (refusal || addVolumeErrorMessage)">
            <FieldError>{{ refusal || addVolumeErrorMessage }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="isClickedAddVolumeConfirm"
          @click="isAddVolumeDialogOpen = false"
        >
          Cancel
        </Button>
        <Button
          size="sm"
          :disabled="readOnly || !volume.name.trim() || !volume.path.trim()"
          @click="onClickAddVolumeConfirm"
        >
          <Spinner v-if="isClickedAddVolumeConfirm" class="animate-spin" />
          Add
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

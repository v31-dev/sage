<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Plus } from '@lucide/vue'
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
import { Field, FieldGroup, FieldLabel, FieldSet, FieldError } from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'

import { type Application, type BackupSchedule, createVolume } from '@/services/api'
import { useAppStore } from '@/stores/app'
import BackupScheduleField from './BackupScheduleField.vue'
import VolumeCommandFields from './VolumeCommandFields.vue'

interface Props {
  application: Application
  loadApplication: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})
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
const readOnly = computed(() => isClickedAddVolumeConfirm.value || !!appStore.changesRefusal)

function openAddVolumeDialog() {
  addVolumeErrorMessage.value = ''
  volume.value = {
    name: '',
    path: '',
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
    await createVolume(props.application.project.name, props.application.name, {
      ...volume.value,
      backup_command: volume.value.backup_command || null,
      restore_command: volume.value.restore_command || null,
    })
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
      <Button size="sm" class="gap-2" @click="openAddVolumeDialog">
        <Plus />
        Add Volume
      </Button>
    </DialogTrigger>
    <DialogContent class="sm:max-w-[400px]">
      <DialogHeader>
        <DialogTitle>Add Volume</DialogTitle>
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
          <Field
            v-if="!isClickedAddVolumeConfirm && (appStore.changesRefusal || addVolumeErrorMessage)"
          >
            <FieldError>{{ appStore.changesRefusal || addVolumeErrorMessage }}</FieldError>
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

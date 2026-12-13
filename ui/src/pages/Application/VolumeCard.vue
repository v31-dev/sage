<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Edit, Trash } from 'lucide-vue-next'
import {
  Card,
  CardHeader,
  CardTitle,
  CardAction,
  CardContent,
  CardFooter,
} from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Field, FieldGroup, FieldLabel, FieldSet, FieldError } from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'
import { Label } from '@/components/ui/label'

import {
  type Volume,
  type Application,
  type BackupSchedule,
  backsUpLive,
  deleteVolume,
  updateVolume,
} from '@/services/api'
import SectionTitle from '@/components/SectionTitle.vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import IconButton from '@/components/IconButton.vue'
import VolumeBackupButton from './VolumeBackupButton.vue'
import VolumeRestoreDialog from './VolumeRestoreDialog.vue'
import BackupScheduleField, {
  describeBackupSchedule,
  localBackupSchedule,
} from './BackupScheduleField.vue'
import VolumeCommandFields from './VolumeCommandFields.vue'

interface Props {
  application: Application
  volume: Volume
  loadApplication: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})

const deleteDisabled = computed(() =>
  props.application.containers.some(
    container => container.view.headline !== 'inactive' || container.queued.length > 0
  )
)

const isEditVolumeDialogOpen = ref(false)
const editForm = ref({
  name: '',
  path: '',
  backup_schedule: null as BackupSchedule | null,
  backup_command: '',
  restore_command: '',
})
const editVolumeErrorMessage = ref('')
const isClickedEditVolumeConfirm = ref(false)

function openEditVolumeDialog() {
  editVolumeErrorMessage.value = ''
  editForm.value.name = props.volume.name
  editForm.value.path = props.volume.path
  editForm.value.backup_schedule = props.volume.backup_schedule
  editForm.value.backup_command = props.volume.backup_command ?? ''
  editForm.value.restore_command = props.volume.restore_command ?? ''
  isEditVolumeDialogOpen.value = true
}

async function onClickEditVolumeConfirm() {
  editVolumeErrorMessage.value = ''

  if (!editForm.value.name.trim()) {
    editVolumeErrorMessage.value = 'Please enter a volume name'
    return
  }

  if (!editForm.value.path.trim()) {
    editVolumeErrorMessage.value = 'Please enter a volume path'
    return
  }

  try {
    isClickedEditVolumeConfirm.value = true
    await updateVolume(props.application.project.name, props.application.name, props.volume.name, {
      ...editForm.value,
      backup_command: editForm.value.backup_command || null,
      restore_command: editForm.value.restore_command || null,
    })
    isEditVolumeDialogOpen.value = false
    await props.loadApplication()
    toast.success('Volume updated successfully')
  } catch (err) {
    editVolumeErrorMessage.value = err instanceof Error ? err.message : 'Failed to update volume'
  } finally {
    isClickedEditVolumeConfirm.value = false
  }
}

async function onClickConfirmDelete() {
  await deleteVolume(props.application.project.name, props.application.name, props.volume.name)
  await props.loadApplication()
  toast.success('Volume deleted successfully')
}
</script>

<template>
  <Card>
    <CardHeader class="flex items-center justify-between border-b">
      <CardTitle>
        <SectionTitle :title="props.volume.name" />
      </CardTitle>
      <CardAction>
        <div class="flex items-center gap-1">
          <IconButton :icon="Edit" label="Edit" @click="openEditVolumeDialog" />
          <ConfirmationButton
            triggerText="Delete"
            title="Delete Volume"
            body="The volume and all its backups are deleted. This can't be undone."
            :description="props.volume.name"
            :icon="Trash"
            icon-only
            destructive
            :disabled="deleteDisabled"
            :onConfirm="onClickConfirmDelete"
          />
        </div>
      </CardAction>
    </CardHeader>
    <CardContent class="space-y-4">
      <div>
        <Label>Path</Label>
        <p class="text-sm text-muted-foreground break-all">
          {{ props.volume.path }}
        </p>
      </div>
      <div>
        <Label>Backup Schedule</Label>
        <p class="text-sm text-muted-foreground">
          {{ describeBackupSchedule(props.volume.backup_schedule) }}
        </p>
        <p
          v-if="localBackupSchedule(props.volume.backup_schedule)"
          class="text-xs text-muted-foreground"
        >
          {{ localBackupSchedule(props.volume.backup_schedule) }}
        </p>
      </div>
      <div>
        <Label>Backup</Label>
        <p class="text-sm text-muted-foreground" data-backup-kind>
          {{
            backsUpLive(props.volume)
              ? 'Backed up while the container runs, by its command'
              : 'Backed up with the container stopped; a scheduled backup pauses it'
          }}
        </p>
      </div>
      <p v-if="deleteDisabled" class="text-sm text-muted-foreground">
        Deleting a volume needs every container stopped.
      </p>
    </CardContent>
    <CardFooter class="border-t flex gap-2">
      <VolumeBackupButton
        :application="props.application"
        :volume="props.volume"
        :loadApplication="props.loadApplication"
      />
      <VolumeRestoreDialog
        :application="props.application"
        :volume="props.volume"
        :loadApplication="props.loadApplication"
      />
    </CardFooter>
  </Card>

  <!-- Edit Volume Dialog -->
  <Dialog v-model:open="isEditVolumeDialogOpen">
    <DialogContent class="sm:max-w-[400px]">
      <DialogHeader>
        <DialogTitle>Edit Volume</DialogTitle>
        <DialogDescription>
          {{ props.volume.name }}
        </DialogDescription>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field>
            <FieldLabel for="edit-volume-name"> Name </FieldLabel>
            <Input id="edit-volume-name" v-model="editForm.name" placeholder="e.g. data" />
          </Field>
          <Field>
            <FieldLabel for="edit-volume-path"> Path </FieldLabel>
            <Input
              id="edit-volume-path"
              v-model="editForm.path"
              placeholder="e.g. /var/lib/postgresql"
            />
          </Field>
          <BackupScheduleField
            :id="`edit-volume-backup-${props.volume.id}`"
            v-model="editForm.backup_schedule"
          />
          <VolumeCommandFields
            :id="`edit-volume-${props.volume.id}`"
            v-model:backup-command="editForm.backup_command"
            v-model:restore-command="editForm.restore_command"
          />
          <Field>
            <FieldError v-if="editVolumeErrorMessage">{{ editVolumeErrorMessage }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="isClickedEditVolumeConfirm"
          @click="isEditVolumeDialogOpen = false"
        >
          Cancel
        </Button>
        <Button
          size="sm"
          :disabled="isClickedEditVolumeConfirm || !editForm.name.trim()"
          @click="onClickEditVolumeConfirm"
        >
          <Spinner v-if="isClickedEditVolumeConfirm" class="animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Clock, Trash } from '@lucide/vue'
import {
  Card,
  CardHeader,
  CardTitle,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
} from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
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

import {
  type Volume,
  type Application,
  type BackupSchedule,
  backsUpLive,
  deleteVolume,
  updateVolume,
} from '@/services/api'
import SectionTitle from '@/components/SectionTitle.vue'
import CopyableId from '@/components/CopyableId.vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import EditButton from '@/components/EditButton.vue'
import { useAppStore } from '@/stores/app'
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
const appStore = useAppStore()

const localSchedule = computed(() => localBackupSchedule(props.volume.backup_schedule))

// How a backup of the volume is taken: live by its command, or with the container stopped.
const backupKind = computed(() =>
  backsUpLive(props.volume)
    ? { label: 'Live', explained: 'Backed up while the container runs, by its command' }
    : {
        label: 'Stops container',
        explained: 'Backed up with the container stopped; a scheduled backup pauses it',
      }
)

const deleteReason = computed(() => {
  if (props.application.containers.some(container => container.restore_incident)) {
    return "Volumes can't be deleted while a container has an unacknowledged restore."
  }
  if (props.application.containers.some(container => container.view.headline !== 'inactive')) {
    return 'Deleting a volume needs every container stopped.'
  }
  if (props.application.containers.some(container => container.queued.length > 0)) {
    return 'A container has a pending action.'
  }
  return undefined
})

const deleteBackups = ref(false)
const deleteBody = computed(() =>
  appStore.s3Configured
    ? "The volume is deleted. Backups in the configured S3 store are kept unless you select the option below. This can't be undone."
    : "The volume is deleted. No S3 store is configured, so any existing backup archives are left untouched. This can't be undone."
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
const editReadOnly = computed(() => isClickedEditVolumeConfirm.value || !!appStore.changesRefusal)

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
  if (editReadOnly.value) return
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
    await props.loadApplication()
    isEditVolumeDialogOpen.value = false
    toast.success('Volume updated successfully')
  } catch (err) {
    editVolumeErrorMessage.value = err instanceof Error ? err.message : 'Failed to update volume'
  } finally {
    isClickedEditVolumeConfirm.value = false
  }
}

async function onClickConfirmDelete() {
  await deleteVolume(
    props.application.project.name,
    props.application.name,
    props.volume.name,
    appStore.s3Configured && deleteBackups.value
  )
  await props.loadApplication()
  toast.success('Volume deleted successfully')
}
</script>

<template>
  <Card>
    <CardHeader class="border-b">
      <CardTitle>
        <SectionTitle :title="props.volume.name" />
      </CardTitle>
      <CardDescription class="text-xs">
        Path: <span class="break-all font-mono" data-volume-path>{{ props.volume.path }}</span>
      </CardDescription>
      <CopyableId :id="props.volume.id" labelled />
      <CardAction>
        <div class="flex items-center gap-1">
          <EditButton :saving="isClickedEditVolumeConfirm" @click="openEditVolumeDialog" />
          <ConfirmationButton
            v-model:checked="deleteBackups"
            triggerText="Delete"
            title="Delete Volume"
            :body="deleteBody"
            :checkbox-label="appStore.s3Configured ? 'Also delete the S3 backups' : undefined"
            :description="props.volume.name"
            :icon="Trash"
            icon-only
            destructive
            :disabled="!!deleteReason"
            :disabled-reason="deleteReason"
            :onConfirm="onClickConfirmDelete"
          />
        </div>
      </CardAction>
    </CardHeader>
    <CardContent>
      <TooltipProvider>
        <div class="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <Tooltip :disabled="!localSchedule">
            <TooltipTrigger as-child>
              <span class="inline-flex items-center gap-1.5" tabindex="0" data-schedule>
                <Clock class="size-4" />{{ describeBackupSchedule(props.volume.backup_schedule) }}
              </span>
            </TooltipTrigger>
            <TooltipContent v-if="localSchedule">{{ localSchedule }}</TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger as-child>
              <span tabindex="0" class="inline-flex">
                <Badge variant="outline" data-backup-kind :data-explained="backupKind.explained">
                  {{ backupKind.label }}
                </Badge>
              </span>
            </TooltipTrigger>
            <TooltipContent>{{ backupKind.explained }}</TooltipContent>
          </Tooltip>
        </div>
      </TooltipProvider>
    </CardContent>
    <CardFooter class="grid grid-cols-2 gap-2 border-t">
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
      <FieldSet :disabled="editReadOnly">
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
            :disabled="editReadOnly"
          />
          <VolumeCommandFields
            :id="`edit-volume-${props.volume.id}`"
            v-model:backup-command="editForm.backup_command"
            v-model:restore-command="editForm.restore_command"
          />
          <Field
            v-if="
              !isClickedEditVolumeConfirm && (appStore.changesRefusal || editVolumeErrorMessage)
            "
          >
            <FieldError>{{ appStore.changesRefusal || editVolumeErrorMessage }}</FieldError>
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
          :disabled="editReadOnly || !editForm.name.trim() || !editForm.path.trim()"
          @click="onClickEditVolumeConfirm"
        >
          <Spinner v-if="isClickedEditVolumeConfirm" class="animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

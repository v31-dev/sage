<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import { ArchiveRestore } from '@lucide/vue'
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
import { ItemGroup } from '@/components/ui/item'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import { useWatchedState } from '@/composables/useWatchedState'
import {
  deleteVolumeBackup,
  downloadVolumeBackup,
  fetchApplication,
  fetchProjects,
  fetchVolumeBackups,
  restoreVolumeBackup,
  updateVolumeBackupNote,
  type Application,
  type Backup,
  type ProjectPage,
  type Volume,
} from '@/services/api'
import VolumeBackupRow from './VolumeBackupRow.vue'

// Lists a volume's backups, newest first, defaulting to this volume and switching when another project, application
// or volume is picked at the top. One row's restore or note editor is open at a time.
const props = defineProps<{
  application: Application
  volume: Volume
  loadApplication: () => Promise<void>
}>()

const isOpen = ref(false)
const volumesLoading = ref(false)
const volumesError = ref('')
const isRestoring = ref(false)
const restoringId = ref('')
const editingNoteId = ref('')
const projects = ref<ProjectPage[]>([])
const sourceProject = ref('')
const sourceApplication = ref('')
const sourceVolume = ref('')
const sourceVolumes = ref<Volume[]>([])
let openGen = 0
let sourceGen = 0

const projectOptions = computed(() => {
  const listed = projects.value.filter(
    project => project.applications.length > 0 || project.name === props.application.project.name
  )
  if (listed.length > 0) return listed
  return [
    {
      name: props.application.project.name,
      label: props.application.project.label,
      applications: [{ name: props.application.name, label: props.application.label }],
    },
  ]
})
const applicationOptions = computed(
  () =>
    projectOptions.value.find(project => project.name === sourceProject.value)?.applications ?? []
)
const activeSourceVolume = computed(
  () => sourceVolumes.value.find(volume => volume.name === sourceVolume.value) ?? null
)
const isOwnVolume = computed(
  () =>
    sourceProject.value === props.application.project.name &&
    sourceApplication.value === props.application.name &&
    sourceVolume.value === props.volume.name
)

// The chosen volume's backups, followed while the dialog is open.
const backupsTopic = computed(() =>
  isOpen.value && activeSourceVolume.value ? `volume-backups:${activeSourceVolume.value.id}` : null
)
const followed = useWatchedState<Backup[]>({
  topic: backupsTopic,
  load: () => fetchVolumeBackups(sourceProject.value, sourceApplication.value, sourceVolume.value),
  errorMessage: 'Failed to load backups',
  onState: showBackups,
})
const backups = computed(() => followed.data.value ?? [])
const isLoading = computed(() => volumesLoading.value || followed.loading.value)
const loadError = computed(() => volumesError.value || followed.error.value)

function showBackups(next: Backup[]) {
  const stillActionable = (id: string) =>
    next.some(backup => backup.id === id && backup.status === 'succeeded' && !backup.deleting)
  if (!stillActionable(restoringId.value)) restoringId.value = ''
  if (!stillActionable(editingNoteId.value)) editingNoteId.value = ''
}

function closeRows() {
  restoringId.value = ''
  editingNoteId.value = ''
}

async function onSelectProject(projectName: string) {
  sourceProject.value = projectName
  const nextApp =
    projectName === props.application.project.name
      ? props.application.name
      : (applicationOptions.value[0]?.name ?? '')
  await onSelectApplication(nextApp)
}

async function onSelectApplication(appName: string) {
  sourceApplication.value = appName
  closeRows()
  volumesError.value = ''
  volumesLoading.value = false
  const gen = ++sourceGen
  if (!appName) {
    sourceVolumes.value = []
    sourceVolume.value = ''
    return
  }
  if (
    sourceProject.value === props.application.project.name &&
    appName === props.application.name
  ) {
    sourceVolumes.value = props.application.volumes
    sourceVolume.value = props.volume.name
    return
  }
  sourceVolumes.value = []
  sourceVolume.value = ''
  volumesLoading.value = true
  try {
    const loaded = await fetchApplication(sourceProject.value, appName)
    if (gen !== sourceGen || !isOpen.value) return
    sourceVolumes.value = loaded.volumes
    sourceVolume.value = loaded.volumes[0]?.name ?? ''
  } catch (err) {
    if (gen === sourceGen && isOpen.value) {
      volumesError.value = err instanceof Error ? err.message : 'Failed to load volumes'
    }
  } finally {
    if (gen === sourceGen) volumesLoading.value = false
  }
}

function onSelectVolume(volumeName: string) {
  sourceVolume.value = volumeName
  closeRows()
}

function toggleRestore(backup: Backup) {
  editingNoteId.value = ''
  restoringId.value = restoringId.value === backup.id ? '' : backup.id
}

function toggleNote(backup: Backup) {
  restoringId.value = ''
  editingNoteId.value = editingNoteId.value === backup.id ? '' : backup.id
}

async function onSaveNote(backup: Backup, note: string | null) {
  await updateVolumeBackupNote(
    sourceProject.value,
    sourceApplication.value,
    sourceVolume.value,
    backup.id,
    note
  )
  await followed.refresh()
}

async function onClickDownload(backup: Backup) {
  try {
    await downloadVolumeBackup(
      sourceProject.value,
      sourceApplication.value,
      sourceVolume.value,
      backup.id
    )
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to download backup')
  }
}

async function onConfirmDelete(backup: Backup) {
  try {
    const { task_id } = await deleteVolumeBackup(
      sourceProject.value,
      sourceApplication.value,
      sourceVolume.value,
      backup.id
    )
    toast.success(task_id ? 'Deleting the backup' : 'Backup deleted')
    await followed.refresh()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to delete backup')
  }
}

async function onClickRestore(backup: Backup, containerId: string, targetVolume: string) {
  if (!containerId) return

  isRestoring.value = true
  try {
    if (isOwnVolume.value) {
      await restoreVolumeBackup(
        props.application.project.name,
        props.application.name,
        props.volume.name,
        backup.id,
        containerId,
        targetVolume
      )
    } else {
      await restoreVolumeBackup(
        props.application.project.name,
        props.application.name,
        props.volume.name,
        backup.id,
        containerId,
        targetVolume,
        {
          project: sourceProject.value,
          application: sourceApplication.value,
          volume: sourceVolume.value,
        }
      )
    }
    toast.success(`Restoring volume ${targetVolume}`)
    await props.loadApplication()
    isOpen.value = false
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to restore volume')
  } finally {
    isRestoring.value = false
  }
}

watch(isOpen, open => {
  const session = ++openGen
  ++sourceGen
  closeRows()
  volumesError.value = ''
  volumesLoading.value = false
  if (!open) {
    sourceVolumes.value = []
    sourceVolume.value = ''
    return
  }

  sourceProject.value = props.application.project.name
  sourceApplication.value = props.application.name
  sourceVolumes.value = props.application.volumes
  sourceVolume.value = props.volume.name
  fetchProjects()
    .then(list => {
      if (isOpen.value && session === openGen) projects.value = list
    })
    .catch(() => {})
})
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <Button size="sm" variant="outline"><ArchiveRestore />Restore</Button>
    </DialogTrigger>
    <DialogContent class="flex flex-col sm:max-w-3xl">
      <DialogHeader>
        <DialogTitle>Restore {{ props.volume.name }}</DialogTitle>
        <DialogDescription>
          Choose a volume to list its backups, newest first. A restore replaces the files of the
          chosen volume with the backup, then runs its restore command if it has one. Backups are
          deleted after 60 days.
        </DialogDescription>
      </DialogHeader>

      <div class="grid gap-3 sm:grid-cols-3" data-source-picker>
        <div class="space-y-2">
          <Label for="restore-source-project">Project</Label>
          <Select
            :model-value="sourceProject"
            data-source-project
            @update:model-value="value => onSelectProject(String(value))"
          >
            <SelectTrigger id="restore-source-project" class="w-full">
              <SelectValue placeholder="Select a project" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem
                v-for="project in projectOptions"
                :key="project.name"
                :value="project.name"
              >
                {{ project.label }}
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div class="space-y-2">
          <Label for="restore-source-application">Application</Label>
          <Select
            :model-value="sourceApplication"
            :disabled="applicationOptions.length === 0"
            data-source-application
            @update:model-value="value => onSelectApplication(String(value))"
          >
            <SelectTrigger id="restore-source-application" class="w-full">
              <SelectValue placeholder="Select an application" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem
                v-for="appOption in applicationOptions"
                :key="appOption.name"
                :value="appOption.name"
              >
                {{ appOption.label }}
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div class="space-y-2">
          <Label for="restore-source-volume">Volume</Label>
          <Select
            :model-value="sourceVolume"
            :disabled="sourceVolumes.length === 0"
            data-source-volume
            @update:model-value="value => onSelectVolume(String(value))"
          >
            <SelectTrigger id="restore-source-volume" class="w-full">
              <SelectValue
                :placeholder="
                  sourceVolumes.length === 0 && !isLoading ? 'No volumes' : 'Select a volume'
                "
              />
            </SelectTrigger>
            <SelectContent>
              <SelectItem
                v-for="volOption in sourceVolumes"
                :key="volOption.id"
                :value="volOption.name"
              >
                {{ volOption.name }}
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>

      <div v-if="isLoading" class="flex items-center justify-center rounded-md border py-8">
        <Spinner class="animate-spin" />
      </div>
      <div v-else-if="loadError" class="text-sm text-destructive">
        {{ loadError }}
      </div>
      <div v-else-if="sourceVolumes.length === 0" class="py-4 text-sm text-muted-foreground">
        This application has no volumes.
      </div>
      <div v-else-if="backups.length === 0" class="py-4 text-sm text-muted-foreground">
        No backups of this volume yet.
      </div>
      <ItemGroup v-else class="min-h-0 flex-1 gap-2 overflow-y-auto">
        <div v-for="backup in backups" :key="backup.id" role="listitem">
          <VolumeBackupRow
            :application="props.application"
            :volume="props.volume"
            :backup="backup"
            :restoring="restoringId === backup.id"
            :editing-note="editingNoteId === backup.id"
            :is-restoring="isRestoring"
            :on-delete="() => onConfirmDelete(backup)"
            :on-save-note="note => onSaveNote(backup, note)"
            @toggle-restore="toggleRestore(backup)"
            @toggle-note="toggleNote(backup)"
            @close-restore="restoringId = ''"
            @close-note="editingNoteId = ''"
            @download="onClickDownload(backup)"
            @restore="
              (containerId, targetVolume) => onClickRestore(backup, containerId, targetVolume)
            "
          />
        </div>
      </ItemGroup>

      <DialogFooter>
        <Button size="sm" type="button" variant="outline" @click="isOpen = false">Close</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

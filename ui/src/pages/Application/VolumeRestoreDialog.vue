<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import { ArchiveRestore } from '@lucide/vue'
import CopyableId from '@/components/CopyableId.vue'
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
  deleteBackup,
  downloadBackup,
  fetchUnknownBackups,
  updateBackupNote,
  fetchApplication,
  fetchProjects,
  fetchVolumeBackups,
  restoreVolumeBackup,
  type Application,
  type Backup,
  type ProjectPage,
  type Volume,
} from '@/services/api'
import VolumeBackupRow from './VolumeBackupRow.vue'

// Lists a volume's backups, newest first, defaulting to this volume and switching when another project, application
// or volume is picked at the top. Volumes no longer configured are picked too, each by its ID and the names its backups recorded.
// One row's restore or note editor is open at a time.
const props = defineProps<{
  application: Application
  volume: Volume
  loadApplication: () => Promise<void>
}>()

const isOpen = ref(false)
const volumesLoading = ref(false)
const volumesError = ref('')
const projectsError = ref('')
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

interface Option {
  value: string
  label: string
  unknown?: boolean
  id?: string
}

// The usable backups of unknown volumes, followed while the dialog is open. A corrupted one can't be restored, so it is
// only on the Backups page.
const followedUnknown = useWatchedState<Backup[]>({
  topic: computed(() => (isOpen.value ? 'unknown-backups' : null)),
  load: fetchUnknownBackups,
  errorMessage: 'Failed to load backups',
})
const unknownBackups = computed(() =>
  (followedUnknown.data.value ?? []).filter(backup => backup.status === 'succeeded')
)

// The configured options, then the recorded names that none of them has.
function withUnknown(configured: Option[], recorded: (string | null)[]): Option[] {
  const known = new Set(configured.map(option => option.value))
  const names = [...new Set(recorded)].filter(name => name !== null && !known.has(name)) as string[]
  return [...configured, ...names.sort().map(name => ({ value: name, label: name, unknown: true }))]
}

const ownProject = computed(() => ({
  ...props.application.project,
  applications: [{ name: props.application.name, label: props.application.label }],
}))
const projectOptions = computed(() => {
  // Until the projects are loaded, which names are unknown can't be told.
  if (projects.value.length === 0) {
    return [{ value: ownProject.value.name, label: ownProject.value.label }] as Option[]
  }
  const recorded = unknownBackups.value.map(backup => backup.source_project_name)
  return withUnknown(
    projects.value
      .filter(
        project =>
          project.applications.length > 0 ||
          project.name === ownProject.value.name ||
          recorded.includes(project.name)
      )
      .map(project => ({ value: project.name, label: project.label })),
    recorded
  )
})
const applicationOptions = computed(() => {
  const listed = projects.value.length > 0 ? projects.value : [ownProject.value]
  const configured =
    listed.find(project => project.name === sourceProject.value)?.applications ?? []
  return withUnknown(
    configured.map(application => ({ value: application.name, label: application.label })),
    projects.value.length === 0
      ? []
      : unknownBackups.value
          .filter(backup => backup.source_project_name === sourceProject.value)
          .map(backup => backup.source_application_name)
  )
})
const unknownHere = computed(() =>
  unknownBackups.value.filter(
    backup =>
      backup.source_project_name === sourceProject.value &&
      backup.source_application_name === sourceApplication.value
  )
)
// A volume name has no colon, so an unknown volume is told from a configured one of the same name.
const UNKNOWN = 'unknown:'
// The unknown volumes by ID, as their names can repeat, each under its newest backup's name for it.
const unknownVolumes = computed<Option[]>(() => {
  const names = new Map<string, string>()
  for (const { source_volume_id: id, source_volume_name: name } of unknownHere.value) {
    if (id && !names.has(id)) names.set(id, name ?? id)
  }
  return [...names]
    .map(([id, label]) => ({ value: UNKNOWN + id, label, unknown: true, id }))
    .sort((a, b) => a.label.localeCompare(b.label))
})
const volumeOptions = computed<Option[]>(() => [
  ...sourceVolumes.value.map(volume => ({ value: volume.name, label: volume.name })),
  ...unknownVolumes.value,
])
const chosen = computed(
  () => volumeOptions.value.find(option => option.value === sourceVolume.value) ?? null
)
const unknown = computed(() => !!chosen.value?.unknown)
// The chosen volume's backups, followed while the dialog is open.
const backupsTopic = computed(() => {
  const volume = sourceVolumes.value.find(volume => volume.name === sourceVolume.value)
  return isOpen.value && volume ? `volume-backups:${volume.id}` : null
})
const followed = useWatchedState<Backup[]>({
  topic: backupsTopic,
  load: () => fetchVolumeBackups(sourceProject.value, sourceApplication.value, sourceVolume.value),
  errorMessage: 'Failed to load backups',
})
const backups = computed(() =>
  unknown.value
    ? unknownHere.value.filter(backup => backup.source_volume_id === chosen.value!.id)
    : (followed.data.value ?? [])
)
watch(backups, showBackups)
// Those of an unknown volume are at hand, whatever became of the application's own volumes.
const isLoading = computed(() => !unknown.value && (volumesLoading.value || followed.loading.value))
const loadError = computed(() => (unknown.value ? '' : volumesError.value || followed.error.value))
const refresh = () => (unknown.value ? followedUnknown.refresh() : followed.refresh())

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
      : (applicationOptions.value[0]?.value ?? '')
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
  if (applicationOptions.value.find(option => option.value === appName)?.unknown) {
    sourceVolume.value = volumeOptions.value[0]?.value ?? ''
    return
  }
  volumesLoading.value = true
  try {
    const loaded = await fetchApplication(sourceProject.value, appName)
    if (gen !== sourceGen || !isOpen.value) return
    sourceVolumes.value = loaded.volumes
    // An unknown volume may have been picked meanwhile.
    sourceVolume.value ||= volumeOptions.value[0]?.value ?? ''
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
  await updateBackupNote(backup.id, note)
  await refresh()
}

async function onClickDownload(backup: Backup) {
  try {
    await downloadBackup(backup.id)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to download backup')
  }
}

async function onConfirmDelete(backup: Backup) {
  try {
    await deleteBackup(backup.id)
    toast.success('Deleting the backup')
    await refresh()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to delete backup')
  }
}

async function onClickRestore(backup: Backup, containerId: string, targetVolume: string) {
  if (!containerId) return

  isRestoring.value = true
  try {
    await restoreVolumeBackup(
      props.application.project.name,
      props.application.name,
      props.volume.name,
      backup.id,
      containerId,
      targetVolume
    )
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
  projectsError.value = ''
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
    .catch(err => {
      if (!isOpen.value || session !== openGen) return
      projectsError.value = err instanceof Error ? err.message : 'Failed to load projects'
    })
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
          Replaces the volume's files with a backup's, then runs its restore command, if any.
          Backups are kept for 60 days. The newest 3 usable backups per volume and container stay
          until deleted.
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
              <SelectItem v-for="option in projectOptions" :key="option.value" :value="option.value"
                >{{ option.label
                }}<span v-if="option.unknown" class="text-muted-foreground">
                  (unknown)</span
                ></SelectItem
              >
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
                v-for="option in applicationOptions"
                :key="option.value"
                :value="option.value"
                >{{ option.label
                }}<span v-if="option.unknown" class="text-muted-foreground">
                  (unknown)</span
                ></SelectItem
              >
            </SelectContent>
          </Select>
        </div>
        <div class="space-y-2">
          <Label for="restore-source-volume">Volume</Label>
          <Select
            :model-value="sourceVolume"
            :disabled="volumeOptions.length === 0"
            data-source-volume
            @update:model-value="value => onSelectVolume(String(value))"
          >
            <SelectTrigger id="restore-source-volume" class="w-full">
              <SelectValue
                :placeholder="
                  volumeOptions.length === 0 && !isLoading ? 'No volumes' : 'Select a volume'
                "
              />
            </SelectTrigger>
            <SelectContent>
              <SelectItem v-for="option in volumeOptions" :key="option.value" :value="option.value"
                >{{ option.label
                }}<span v-if="option.unknown" class="text-muted-foreground"> (unknown)</span
                ><template v-if="option.id" #trailing
                  ><span class="text-xs text-muted-foreground"
                    >ID: <span class="font-mono">{{ option.id }}</span></span
                  ></template
                ></SelectItem
              >
            </SelectContent>
          </Select>
          <CopyableId v-if="chosen?.id" :id="chosen.id" labelled />
        </div>
      </div>

      <p v-if="projectsError" class="text-sm text-destructive">
        Other projects could not be loaded: {{ projectsError }}
      </p>
      <p v-if="followedUnknown.error.value" class="text-sm text-destructive">
        Volumes no longer configured could not be loaded: {{ followedUnknown.error.value }}
      </p>

      <div v-if="isLoading" class="flex items-center justify-center rounded-md border py-8">
        <Spinner class="animate-spin" />
      </div>
      <div v-else-if="loadError" class="text-sm text-destructive">
        {{ loadError }}
      </div>
      <div v-else-if="!chosen" class="py-4 text-sm text-muted-foreground">
        {{ volumeOptions.length === 0 ? 'This application has no volumes.' : 'Select a volume.' }}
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

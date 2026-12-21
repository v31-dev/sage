<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArchiveRestore, Download } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { ItemFooter } from '@/components/ui/item'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import ActionButton from '@/components/ActionButton.vue'
import BackupRow from '@/components/BackupRow.vue'
import {
  refusal,
  restoreRule,
  settledState,
  type Application,
  type Backup,
  type Volume,
} from '@/services/api'
import { useAppStore } from '@/stores/app'

const props = defineProps<{
  application: Application
  volume: Volume
  backup: Backup
  restoring: boolean
  editingNote: boolean
  isRestoring: boolean
  onDelete: () => Promise<void>
  onSaveNote: (note: string | null) => Promise<void>
}>()

const emit = defineEmits<{
  toggleRestore: []
  toggleNote: []
  closeRestore: []
  closeNote: []
  download: []
  restore: [containerId: string, targetVolume: string]
}>()

const appStore = useAppStore()
const selectedContainerId = ref('')
const selectedVolume = ref('')

watch(
  () => props.restoring,
  open => {
    if (!open) return
    selectedContainerId.value = props.application.containers[0]?.id ?? ''
    selectedVolume.value = props.volume.name
  },
  { immediate: true }
)

// The menu opens the note editor; closing it (Cancel, saved, or no longer editable) is the dialog's to record.
function onEditingNote(open: boolean) {
  if (open && !props.editingNote) emit('toggleNote')
  if (!open && props.editingNote) emit('closeNote')
}

const details = computed(() =>
  [
    `Volume ${props.backup.source_volume_name}`,
    props.backup.automatic ? 'scheduled' : 'on request',
    props.backup.worker_hostname && `from ${props.backup.worker_hostname}`,
  ]
    .filter(Boolean)
    .join(' · ')
)

const selectedContainer = computed(
  () =>
    props.application.containers.find(container => container.id === selectedContainerId.value) ??
    null
)

const rule = computed(() => {
  const target = props.application.volumes.find(v => v.name === selectedVolume.value)
  return target ? restoreRule(target) : null
})

// Why the backup can't be restored into the chosen container and volume, as the manager would refuse it; empty when it
// can.
const restoreReason = computed(() => {
  if (appStore.changesRefusal) return appStore.changesRefusal
  const container = selectedContainer.value
  if (!container) return 'No containers to restore into.'
  if (!rule.value) return 'No volume is chosen.'
  const refused = refusal(container, 'restore')
  if (refused) return `This container is ${refused}.`
  const settled = settledState(container.view)
  if (!rule.value.some(state => state === settled)) {
    const needed = rule.value.length > 1 ? 'running or stopped' : rule.value[0]
    return `A restore into this volume needs the container ${needed}.`
  }
  return ''
})

const restoreDisabled = computed(() => !!restoreReason.value || props.isRestoring)
const readOnly = computed(() => props.isRestoring || !!appStore.changesRefusal)
</script>

<template>
  <BackupRow
    :backup="props.backup"
    :details="details"
    :delete-description="`Backup of ${props.backup.source_volume_name}`"
    :expanded="props.restoring"
    :editing-note="props.editingNote"
    :on-delete="props.onDelete"
    :on-save-note="props.onSaveNote"
    @update:editing-note="onEditingNote"
  >
    <template #action>
      <Button
        size="sm"
        variant="outline"
        :aria-expanded="props.restoring"
        data-restore-toggle
        @click="emit('toggleRestore')"
      >
        <ArchiveRestore />Restore
      </Button>
    </template>
    <template #menu>
      <DropdownMenuItem data-download @select="emit('download')">
        <Download />Download
      </DropdownMenuItem>
    </template>
    <template #expanded>
      <ItemFooter
        v-if="props.restoring"
        class="basis-full flex-col items-stretch gap-3"
        data-restore
      >
        <div class="grid gap-3 sm:grid-cols-2">
          <div class="space-y-2">
            <Label>Into the container on</Label>
            <Select v-model="selectedContainerId" :disabled="readOnly">
              <SelectTrigger class="w-full">
                <SelectValue placeholder="Select a container" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem
                  v-for="container in props.application.containers"
                  :key="container.id"
                  :value="container.id"
                >
                  {{ container.worker.hostname }} ({{ container.view.headline }})
                </SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div class="space-y-2">
            <Label>Into the volume</Label>
            <Select v-model="selectedVolume" :disabled="readOnly">
              <SelectTrigger class="w-full">
                <SelectValue placeholder="Select a volume" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem
                  v-for="targetVol in props.application.volumes"
                  :key="targetVol.id"
                  :value="targetVol.name"
                >
                  {{ targetVol.name }}
                </SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
        <p v-if="restoreReason" class="text-sm text-muted-foreground" data-restore-reason>
          {{ restoreReason }}
        </p>
        <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button size="sm" variant="outline" @click="emit('closeRestore')">Cancel</Button>
          <ActionButton
            :disabled="restoreDisabled"
            :reason="restoreReason || undefined"
            @click="emit('restore', selectedContainerId, selectedVolume)"
          >
            <Spinner v-if="props.isRestoring" class="animate-spin" />
            <ArchiveRestore v-else />Restore here
          </ActionButton>
        </div>
      </ItemFooter>
    </template>
  </BackupRow>
</template>

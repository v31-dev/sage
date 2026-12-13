<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArchiveRestore, Download, Pencil, Trash } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent } from '@/components/ui/collapsible'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemFooter,
  ItemTitle,
} from '@/components/ui/item'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import BackupNoteEditor from '@/components/BackupNoteEditor.vue'
import BackupState from '@/components/BackupState.vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import { formatDate } from '@/lib/utils'
import {
  refuses,
  restoreRule,
  settledState,
  type Application,
  type Backup,
  type Volume,
} from '@/services/api'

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

const actionable = computed(() => props.backup.status !== 'running' && !props.backup.deleting)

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

const containerReady = computed(
  () =>
    !!selectedContainer.value &&
    !!rule.value &&
    rule.value.some(state => state === settledState(selectedContainer.value!.view)) &&
    !refuses(selectedContainer.value, 'restore')
)

const needed = computed(() => {
  const states = rule.value ?? []
  return states.length > 1 ? 'running or stopped' : (states[0] ?? 'stopped')
})

const restoreDisabled = computed(() => !containerReady.value || props.isRestoring)
</script>

<template>
  <Collapsible :open="props.restoring || props.editingNote" asChild>
    <Item variant="outline" class="flex-wrap" :data-backup="props.backup.id">
      <ItemContent class="min-w-60">
        <ItemTitle>{{ formatDate(props.backup.created_at) }}</ItemTitle>
        <ItemDescription>{{ details }}</ItemDescription>
        <p v-if="props.backup.note" class="break-words text-sm" data-note>
          {{ props.backup.note }}
        </p>
        <BackupState :backup="props.backup" />
      </ItemContent>
      <ItemActions v-if="actionable" class="gap-2">
        <template v-if="props.backup.status === 'succeeded'">
          <Button
            size="sm"
            variant="outline"
            :disabled="props.backup.saving_note"
            :aria-expanded="props.editingNote"
            @click="emit('toggleNote')"
          >
            <Pencil />Note
          </Button>
          <Button size="sm" variant="outline" @click="emit('download')">
            <Download />Download
          </Button>
          <Button
            size="sm"
            variant="outline"
            :aria-expanded="props.restoring"
            @click="emit('toggleRestore')"
          >
            <ArchiveRestore />Restore
          </Button>
        </template>
        <ConfirmationButton
          triggerText="Delete"
          :title="'Delete backup ' + formatDate(props.backup.created_at)"
          body="This backup is deleted from the store. This can't be undone."
          :description="`Backup of ${props.backup.source_volume_name}`"
          :icon="Trash"
          destructive
          :onConfirm="props.onDelete"
        />
      </ItemActions>
      <CollapsibleContent asChild>
        <ItemFooter
          v-if="props.restoring"
          class="basis-full flex-col items-stretch gap-3"
          data-restore
        >
          <div class="grid gap-3 sm:grid-cols-2">
            <div class="space-y-2">
              <Label>Into the container on</Label>
              <Select v-model="selectedContainerId">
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
              <Select v-model="selectedVolume">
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
          <p
            v-if="selectedContainer && rule && !containerReady"
            class="text-sm text-muted-foreground"
          >
            A restore into this volume needs the container {{ needed }}.
          </p>
          <div class="flex justify-end gap-2">
            <Button size="sm" variant="outline" @click="emit('closeRestore')">Cancel</Button>
            <Button
              size="sm"
              :disabled="restoreDisabled"
              @click="emit('restore', selectedContainerId, selectedVolume)"
            >
              <Spinner v-if="props.isRestoring" class="animate-spin" />
              <ArchiveRestore v-else />Restore here
            </Button>
          </div>
        </ItemFooter>
        <BackupNoteEditor
          v-else-if="props.editingNote"
          :note="props.backup.note"
          :save="props.onSaveNote"
          @close="emit('closeNote')"
        />
      </CollapsibleContent>
    </Item>
  </Collapsible>
</template>

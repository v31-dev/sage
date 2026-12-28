<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useClipboard } from '@vueuse/core'
import { toast } from 'vue-sonner'
import { Copy, Ellipsis, Pencil, Trash } from '@lucide/vue'
import { Collapsible, CollapsibleContent } from '@/components/ui/collapsible'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Item, ItemActions, ItemContent, ItemDescription, ItemTitle } from '@/components/ui/item'
import BackupNoteEditor from '@/components/BackupNoteEditor.vue'
import FieldHelp from '@/components/FieldHelp.vue'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import IconButton from '@/components/IconButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { backupIndicator } from '@/lib/indicators'
import { TONES } from '@/lib/tone'
import { formatDate } from '@/lib/utils'
import { backupBusyReason, type Backup } from '@/services/api'
import { useAppStore } from '@/stores/app'

// One backup in a list: when it was taken and its state, one line of `details` with an optional `hint` in a
// tooltip (or why it was not taken), its note,
// the list's own visible `action`, and a ⋯ menu with the note, the list's `menu` items, the S3 path, then the list's
// `danger` items and Delete; `actionOnly` leaves the menu out. `expanded` shows the list's `expanded` content below the row, as the note editor shows.
const props = defineProps<{
  backup: Backup
  details: string
  hint?: string
  deleteDescription: string
  expanded?: boolean
  actionOnly?: boolean
  onDelete: () => Promise<void>
  onSaveNote: (note: string | null) => Promise<void>
}>()

defineSlots<{
  action(): unknown
  menu(): unknown
  danger(): unknown
  notice(): unknown
  expanded(): unknown
}>()

const editingNote = defineModel<boolean>('editingNote', { default: false })
const appStore = useAppStore()

const taken = computed(() => props.backup.status === 'succeeded')
const archived = computed(() => taken.value || props.backup.status === 'corrupted')
const busyReason = computed(() => backupBusyReason(props.backup))
const editNoteReason = computed(
  () => appStore.changesRefusal || (props.backup.saving_note ? 'Saving note…' : undefined)
)
const deleteBody = computed(() =>
  archived.value
    ? "This backup is deleted from the configured S3 store. This can't be undone."
    : "This entry is removed, with anything the backup left in the configured S3 store. This can't be undone."
)
const reasonClass = computed(() =>
  ['failed', 'corrupted'].includes(props.backup.status) ? TONES.error.text : TONES.neutral.text
)
const deleteOpen = ref(false)

// A note can only be edited on a taken backup that is not being deleted.
watch(
  () => [props.backup.status, props.backup.deleting],
  () => {
    if (!taken.value || props.backup.deleting) editingNote.value = false
  }
)

const { copy, isSupported: canCopy } = useClipboard()

async function copyPath() {
  await copy(props.backup.s3_path)
  toast.success('S3 path copied')
}
</script>

<template>
  <Collapsible :open="editingNote || props.expanded" as-child>
    <Item variant="outline" size="sm" class="flex-wrap" :data-backup="props.backup.id">
      <ItemContent class="min-w-[min(15rem,100%)]">
        <ItemTitle class="flex flex-wrap items-center gap-2">
          {{ formatDate(props.backup.created_at) }}
          <StateIndicator v-bind="backupIndicator(props.backup)" show-label />
        </ItemTitle>
        <ItemDescription v-if="props.backup.reason" :class="reasonClass" data-reason>
          {{ props.backup.reason }}
        </ItemDescription>
        <div v-else class="flex items-center gap-1.5">
          <ItemDescription class="line-clamp-none wrap-anywhere" data-details>{{
            props.details
          }}</ItemDescription>
          <FieldHelp v-if="props.hint" :text="props.hint" />
        </div>
        <slot name="notice" />
        <p
          v-if="props.backup.note"
          class="break-words text-sm italic text-muted-foreground"
          data-note
        >
          “{{ props.backup.note }}”
        </p>
      </ItemContent>

      <ItemActions v-if="!busyReason" class="ml-auto flex-wrap gap-2">
        <slot v-if="taken" name="action" />
        <DropdownMenu v-if="!props.actionOnly">
          <DropdownMenuTrigger as-child>
            <IconButton :icon="Ellipsis" label="More actions" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <template v-if="taken">
              <DropdownMenuItem
                :disabled="!!editNoteReason"
                data-edit-note
                @select="editingNote = true"
              >
                <Pencil />
                <div>
                  <div>{{ props.backup.note ? 'Edit note' : 'Add note' }}</div>
                  <div v-if="editNoteReason" class="text-xs text-muted-foreground">
                    {{ editNoteReason }}
                  </div>
                </div>
              </DropdownMenuItem>
              <slot name="menu" />
            </template>
            <template v-if="archived">
              <DropdownMenuItem v-if="canCopy" data-copy-path @select="copyPath">
                <Copy />Copy S3 path
              </DropdownMenuItem>
              <DropdownMenuSeparator v-if="canCopy || taken" />
            </template>
            <slot v-if="taken" name="danger" />
            <DropdownMenuItem
              variant="destructive"
              :disabled="!!appStore.changesRefusal"
              data-delete
              @select="deleteOpen = true"
            >
              <Trash />
              <div>
                <div>Delete</div>
                <div v-if="appStore.changesRefusal" class="text-xs text-muted-foreground">
                  {{ appStore.changesRefusal }}
                </div>
              </div>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </ItemActions>

      <CollapsibleContent as-child>
        <BackupNoteEditor
          v-if="editingNote"
          :note="props.backup.note"
          :save="props.onSaveNote"
          @close="editingNote = false"
        />
        <slot v-else name="expanded" />
      </CollapsibleContent>
    </Item>
  </Collapsible>

  <ConfirmationDialog
    v-model:open="deleteOpen"
    :title="`Delete backup ${formatDate(props.backup.created_at)}`"
    :description="props.deleteDescription"
    :body="deleteBody"
    confirm-text="Delete"
    :refusal="busyReason"
    destructive
    :on-confirm="props.onDelete"
  />
</template>

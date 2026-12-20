<script setup lang="ts">
import { computed, ref } from 'vue'
import { Ellipsis, Trash } from '@lucide/vue'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import IconButton from '@/components/IconButton.vue'
import type { BackupStore } from '@/services/api'
import { useAppStore } from '@/stores/app'

const props = defineProps<{
  configured: boolean
  clearing: boolean
  saved: Record<string, string>
  onClear: (store: BackupStore) => Promise<void>
}>()
const appStore = useAppStore()

const store = computed(() => {
  const { endpoint, bucket, path } = props.saved
  if (endpoint && bucket && path !== undefined) return { endpoint, bucket, path }
  return undefined
})

const refusal = computed(() => {
  if (appStore.changesRefusal) return appStore.changesRefusal
  if (!props.configured) return 'S3 is not configured.'
  if (props.clearing) return 'Backups are being deleted.'
  if (!store.value) return 'The saved S3 location is unavailable.'
  return undefined
})

const confirmation = ref<{ location: string; clear: () => Promise<void> }>()

function openConfirmation() {
  const target = store.value
  if (!target || refusal.value) return
  const key = [target.path.replace(/^\/+|\/+$/g, ''), 'backups'].filter(Boolean).join('/')
  confirmation.value = {
    location: `${target.endpoint} · s3://${target.bucket}/${key}/`,
    clear: () => props.onClear(target),
  }
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem
        variant="destructive"
        :disabled="!!refusal"
        :title="refusal"
        data-delete-backups
        @select="openConfirmation"
      >
        <Trash />
        <div>
          <div>Delete all backups</div>
          <div v-if="appStore.changesRefusal" class="text-xs text-muted-foreground">
            {{ appStore.changesRefusal }}
          </div>
        </div>
      </DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  <ConfirmationDialog
    v-if="confirmation"
    open
    title="Delete all backups"
    :description="confirmation.location"
    :refusal="refusal"
    body="Every object in this folder is deleted for good, including all platform and volume backups. Backups already running finish first. Your S3 settings stay."
    confirm-text="Delete all backups"
    confirm-phrase="delete all backups"
    destructive
    :on-confirm="confirmation.clear"
    @update:open="confirmation = undefined"
  />
</template>

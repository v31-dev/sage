<script setup lang="ts">
import { ref } from 'vue'
import { Ellipsis, Trash } from 'lucide-vue-next'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import IconButton from '@/components/IconButton.vue'

// The S3 section's rare actions: deleting every backup in `location`, available while S3 is configured and no
// deletion runs.
const props = defineProps<{
  configured: boolean
  clearing: boolean
  location?: string
  onClear: () => Promise<void>
}>()

const confirmOpen = ref(false)
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem
        variant="destructive"
        :disabled="!props.configured || props.clearing"
        data-delete-backups
        @select="confirmOpen = true"
      >
        <Trash />Delete all backups
      </DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  <ConfirmationDialog
    v-model:open="confirmOpen"
    title="Delete all backups"
    :description="props.location"
    body="Every platform and volume backup Sage stored here is deleted for good, and goes from the Backups list. Backups already running finish first. Your S3 settings stay."
    confirm-text="Delete all backups"
    confirm-phrase="delete all backups"
    destructive
    :on-confirm="props.onClear"
  />
</template>

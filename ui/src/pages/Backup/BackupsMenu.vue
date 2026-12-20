<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Ellipsis, ScanSearch } from '@lucide/vue'
import { toast } from 'vue-sonner'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Spinner } from '@/components/ui/spinner'
import IconButton from '@/components/IconButton.vue'
import { discoverBackups, type BackupStatus } from '@/services/api'
import { useAppStore } from '@/stores/app'

// `status` is the page's backup status; a search shows as running from the click until the next status says otherwise.
const props = defineProps<{ status: BackupStatus | null }>()

const appStore = useAppStore()
const isDiscovering = ref(false)
const discoverReason = computed(() => {
  if (appStore.changesRefusal) return appStore.changesRefusal
  if (!appStore.s3Configured) return 'S3 is not set up.'
  if (isDiscovering.value) return 'Looking for backups in S3.'
  return undefined
})

watch(
  () => props.status,
  status => (isDiscovering.value = status?.discovery_in_progress ?? false),
  { immediate: true }
)

async function onClickDiscover() {
  if (discoverReason.value) return
  isDiscovering.value = true
  try {
    await discoverBackups()
    toast.success('Looking for backups in S3')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to look for backups')
    isDiscovering.value = false
  }
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton
        :icon="Ellipsis"
        label="More actions"
        :loading="isDiscovering"
        :tooltip="isDiscovering ? 'Looking for backups in S3…' : undefined"
      />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem
        :disabled="!!discoverReason"
        data-discover-backups
        @select="onClickDiscover"
      >
        <Spinner v-if="isDiscovering" class="animate-spin" />
        <ScanSearch v-else />
        <div>
          <div>Discover backups</div>
          <div v-if="discoverReason" class="text-xs text-muted-foreground">
            {{ discoverReason }}
          </div>
        </div>
      </DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Ellipsis, ScanSearch, Server } from '@lucide/vue'
import { toast } from 'vue-sonner'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Spinner } from '@/components/ui/spinner'
import IconButton from '@/components/IconButton.vue'
import { discoverBackups, discoverWorkerBackups, type BackupStatus } from '@/services/api'
import { useAppStore } from '@/stores/app'

// `status` is the page's backup status; a search shows as running from the click until the next status says otherwise.
// Looking on workers is for a new Sage in place of a lost one, so it is offered only while nothing is configured.
const props = defineProps<{ status: BackupStatus | null }>()

const appStore = useAppStore()
const isDiscovering = ref(false)
const isLooking = ref(false)
const busyLabel = computed(() => {
  if (isLooking.value) return 'Looking for backups on workers…'
  return isDiscovering.value ? 'Looking for backups in S3…' : undefined
})
const discoverReason = computed(() => {
  if (appStore.changesRefusal) return appStore.changesRefusal
  if (!appStore.s3Configured) return 'S3 is not set up.'
  if (isDiscovering.value) return 'Looking for backups in S3.'
  return undefined
})
const lookReason = computed(() => {
  if (appStore.changesRefusal) return appStore.changesRefusal
  if (isLooking.value) return 'Looking for backups on workers.'
  return undefined
})

watch(
  () => props.status,
  status => {
    isDiscovering.value = status?.discovery_in_progress ?? false
    isLooking.value = status?.worker_discovery_in_progress ?? false
  },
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

async function onClickLook() {
  if (lookReason.value) return
  isLooking.value = true
  try {
    await discoverWorkerBackups()
    toast.success('Looking for backups on workers')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to look for backups')
    isLooking.value = false
  }
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton
        :icon="Ellipsis"
        label="More actions"
        :loading="!!busyLabel"
        :tooltip="busyLabel"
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
      <DropdownMenuItem
        v-if="props.status?.configured === false"
        :disabled="!!lookReason"
        data-look-on-workers
        @select="onClickLook"
      >
        <Spinner v-if="isLooking" class="animate-spin" />
        <Server v-else />
        <div>
          <div>Look on workers</div>
          <div v-if="lookReason" class="text-xs text-muted-foreground">{{ lookReason }}</div>
        </div>
      </DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
</template>

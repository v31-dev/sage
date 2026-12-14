<script setup lang="ts">
import { ref, watch } from 'vue'
import { discoverBackups, type BackupStatus } from '@/services/api'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { toast } from 'vue-sonner'
import { ScanSearch } from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'

// `status` is the page's backup status; a search shows as running from the click until the next status says otherwise.
const props = defineProps<{ status: BackupStatus | null }>()

const appStore = useAppStore()
const isDiscovering = ref(false)

watch(
  () => props.status,
  status => (isDiscovering.value = status?.discovery_in_progress ?? false),
  { immediate: true }
)

async function onClickDiscover() {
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
  <Button
    variant="outline"
    :disabled="isDiscovering || !appStore.s3Configured"
    @click="onClickDiscover"
  >
    <Spinner v-if="isDiscovering" class="animate-spin" />
    <ScanSearch v-else />
    Discover Backups
  </Button>
</template>

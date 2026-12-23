<script setup lang="ts">
import { computed } from 'vue'
import { OctagonX } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { useAppStore } from '@/stores/app'

const appStore = useAppStore()
const problem = computed(() => appStore.info?.database)
</script>

<template>
  <Alert v-if="problem" variant="destructive" class="rounded-none border-x-0 border-t-0">
    <OctagonX />
    <AlertTitle class="line-clamp-none">{{ problem }}</AlertTitle>
    <AlertDescription>
      Until it can, changes may be refused, and tasks such as Deploys and scheduled backups don't
      start. Running applications aren't affected.
    </AlertDescription>
  </Alert>
</template>

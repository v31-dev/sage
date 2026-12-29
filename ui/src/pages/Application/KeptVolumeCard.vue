<script setup lang="ts">
import { computed } from 'vue'
import { toast } from 'vue-sonner'
import { Trash, TriangleAlert } from '@lucide/vue'
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import CopyableId from '@/components/CopyableId.vue'
import CopyButton from '@/components/CopyButton.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import { TONES } from '@/lib/tone'
import {
  deleteKeptVolume,
  isWorkerWorkable,
  type Application,
  type KeptVolume,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import AddVolumeButton from './AddVolumeButton.vue'

const props = defineProps<{
  application: Application
  volume: KeptVolume
  loadApplication: () => Promise<void>
}>()

const appStore = useAppStore()

const workers = computed(() => props.volume.folders.map(folder => folder.worker))

// Its name and where it was mounted, as far as they are still known.
const known = computed(() => [props.volume.name, props.volume.path].filter(Boolean).join(' · '))

const deleteReason = computed(() => {
  if (props.volume.deleting) return 'This data is being deleted.'
  const offline = workers.value.find(hostname => {
    const worker = appStore.workers?.find(listed => listed.hostname === hostname)
    return !worker || !isWorkerWorkable(worker)
  })
  return offline ? `Worker ${offline} is not online.` : ''
})

async function onConfirmDelete() {
  await deleteKeptVolume(
    props.application.project.name,
    props.application.name,
    props.volume.id,
    props.volume.folders.map(folder => folder.container_id)
  )
  toast.success('Deleting the data of the unused volume')
  await props.loadApplication()
}
</script>

<template>
  <Card class="border-dashed" data-kept-volume>
    <CardHeader class="border-b">
      <CardTitle>
        <SectionTitle title="Volume not in use">
          <TriangleAlert :class="['size-4', TONES.warning.text]" aria-hidden="true" />
        </SectionTitle>
      </CardTitle>
      <div class="space-y-1.5">
        <CardDescription v-if="props.volume.name" class="text-xs" data-known>
          Name: <span class="break-all font-mono">{{ props.volume.name }}</span>
        </CardDescription>
        <CardDescription v-if="props.volume.path" class="text-xs" data-known>
          Path: <span class="break-all font-mono">{{ props.volume.path }}</span>
        </CardDescription>
        <CopyableId :id="props.volume.id" labelled />
      </div>
      <CardAction>
        <ConfirmationButton
          triggerText="Delete"
          title="Delete Unused Volume"
          :body="`The data of this volume is deleted from ${workers.join(', ')}. This can't be undone.`"
          :description="known || props.volume.id"
          :icon="Trash"
          icon-only
          destructive
          :loading="props.volume.deleting"
          :disabled="!!deleteReason"
          :disabledReason="deleteReason"
          :onConfirm="onConfirmDelete"
        />
      </CardAction>
    </CardHeader>
    <CardContent class="space-y-3 text-sm">
      <p class="text-muted-foreground">
        This volume is no longer part of the application, but its data is still on
        {{ workers.length === 1 ? 'its worker' : 'its workers' }}.
      </p>
      <div v-for="folder in props.volume.folders" :key="folder.path" data-kept-volume-folder>
        <p class="font-medium">{{ folder.worker }}</p>
        <div class="flex items-center gap-1.5 text-xs">
          <p class="break-all font-mono text-muted-foreground">{{ folder.path }}</p>
          <CopyButton :text="folder.path" place="text" />
        </div>
      </div>
    </CardContent>
    <CardFooter class="mt-auto border-t">
      <AddVolumeButton
        :application="props.application"
        :kept="props.volume"
        :loadApplication="props.loadApplication"
      />
    </CardFooter>
  </Card>
</template>

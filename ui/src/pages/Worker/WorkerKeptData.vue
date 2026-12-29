<script setup lang="ts">
import { toast } from 'vue-sonner'
import { Trash } from '@lucide/vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import CopyButton from '@/components/CopyButton.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import { deleteKeptFolder, isWorkerWorkable, type KeptFolder, type Worker } from '@/services/api'

const props = defineProps<{
  worker: Worker
  folders: KeptFolder[]
  loadWorkerStatus: () => Promise<void>
}>()

const applicationOf = (folder: KeptFolder) => folder.application ?? 'Unknown application'

const deleteReason = (folder: KeptFolder) =>
  folder.deleting
    ? 'This data is being deleted.'
    : !isWorkerWorkable(props.worker)
      ? 'This worker is not online.'
      : ''

async function onConfirmDelete(folder: KeptFolder) {
  await deleteKeptFolder(props.worker.hostname, folder.container_id)
  toast.success(`Deleting the kept data of ${applicationOf(folder)}`)
  await props.loadWorkerStatus()
}
</script>

<template>
  <section class="space-y-4" data-kept-data>
    <div class="space-y-1">
      <SectionTitle title="Kept Data" :size="4" />
      <p class="text-sm text-muted-foreground">
        These files and volumes belong to containers that are no longer in Sage. To use them again,
        restore a platform backup that has them, then deploy.
      </p>
    </div>

    <div class="divide-y rounded-md border">
      <div
        v-for="folder in props.folders"
        :key="folder.path"
        class="flex flex-col gap-1 px-3 py-2.5 text-sm sm:flex-row sm:items-center sm:justify-between sm:gap-4"
        data-kept-folder
      >
        <div class="shrink-0">
          <span class="font-medium">{{ applicationOf(folder) }}</span>
          <span class="ml-2 text-muted-foreground">App folder</span>
        </div>
        <div class="flex min-w-0 items-center gap-1.5 text-xs">
          <p class="font-mono text-muted-foreground break-all">{{ folder.path }}</p>
          <CopyButton :text="folder.path" place="text" />
          <div class="ml-auto shrink-0">
            <ConfirmationButton
              triggerText="Delete"
              title="Delete Kept Data"
              body="The app's files and the data of all its volumes are deleted from this worker. This can't be undone."
              :description="`${applicationOf(folder)} on ${props.worker.hostname}`"
              :icon="Trash"
              icon-only
              destructive
              :loading="folder.deleting"
              :disabled="!!deleteReason(folder)"
              :disabledReason="deleteReason(folder)"
              :onConfirm="() => onConfirmDelete(folder)"
            />
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

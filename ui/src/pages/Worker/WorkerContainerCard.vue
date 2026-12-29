<script setup lang="ts">
import { computed } from 'vue'
import { ArrowRight, Trash } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { toast } from 'vue-sonner'
import {
  Card,
  CardAction,
  CardContent,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'

import ConfirmationButton from '@/components/ConfirmationButton.vue'
import ContainerStatus from '@/components/ContainerStatus.vue'
import CopyableId from '@/components/CopyableId.vue'
import { type Container, type Worker, deleteContainer } from '@/services/api'
import SectionTitle from '@/components/SectionTitle.vue'

interface Props {
  worker: Worker
  container: Container
  loadWorkerStatus: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})

// Sage does nothing on such a worker's machine: it can't reach it, or it isn't this worker's.
const showForceDelete = computed(
  () =>
    ['offline', 'broken'].includes(props.worker.view.status) ||
    ['owned_elsewhere', 'other_worker'].includes(props.worker.view.reason ?? '')
)
// A forced Delete already running or waiting takes the container away; a non-forced Delete on such a worker still
// needs Force Delete to take it over.
const forceDeleting = computed(
  () =>
    props.container.live === 'force_delete' ||
    props.container.queued.some(request => request.operation === 'force_delete')
)
const applicationLabel = computed(
  () => `${props.container.application.project.label} / ${props.container.application.label}`
)

async function onConfirmForceDelete() {
  await deleteContainer(
    props.container.application.project.name,
    props.container.application.name,
    props.container.id,
    true
  )
  toast.success(`Deleting ${props.container.application.label}`)
  await props.loadWorkerStatus()
}
</script>

<template>
  <Card>
    <CardHeader class="flex items-center justify-between">
      <CardTitle>
        <SectionTitle
          :title="`${props.container.application.project.name}-${props.container.application.name}`"
        />
      </CardTitle>
      <CardAction v-if="showForceDelete">
        <ConfirmationButton
          triggerText="Force Delete"
          title="Delete Container"
          body="The container is removed from Sage now. When its worker is back online, Sage removes it there too, with its volumes' data unless that is from before a platform restore. This can't be undone."
          :description="`Delete ${props.container.application.label} from ${props.worker.view.status} worker ${props.worker.hostname}`"
          :icon="Trash"
          icon-only
          destructive
          :disabled="forceDeleting"
          disabledReason="This container is being deleted."
          :onConfirm="onConfirmForceDelete"
        />
      </CardAction>
    </CardHeader>

    <CardContent class="space-y-2">
      <CopyableId :id="props.container.id" labelled />
      <ContainerStatus :container="props.container" />
    </CardContent>

    <CardFooter class="border-t flex-col space-y-4">
      <Button as-child variant="outline" size="sm" class="w-full min-w-0">
        <RouterLink
          :to="`/applications/${props.container.application.project.name}/${props.container.application.name}`"
          class="w-full min-w-0"
          :title="`Application: ${applicationLabel}`"
        >
          <span class="block truncate">Application: {{ applicationLabel }}</span
          ><ArrowRight />
        </RouterLink>
      </Button>
    </CardFooter>
  </Card>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { toast } from 'vue-sonner'
import { Eraser, ExternalLink } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Card, CardAction, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import CopyButton from '@/components/CopyButton.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { buildIndicator, infraIndicator } from '@/lib/indicators'
import { ENTITY_LINK_CLASS } from '@/lib/tone'
import { formatDate } from '@/lib/utils'
import {
  buildCommitLabel,
  cleanWorkerRegistry,
  isWorkerWorkable,
  type Worker,
  type WorkerRegistry,
  type WorkerRegistryBuild,
} from '@/services/api'

const props = defineProps<{
  worker: Worker
  registry: WorkerRegistry
  loadWorkerStatus: () => Promise<void>
}>()

const registryContainer = computed(() => {
  const entry = props.worker.report.stack.find(([name]) => name === 'registry')
  return entry ? { name: entry[0], status: entry[1] } : null
})

const cleanReason = computed(() =>
  props.registry.cleaning
    ? 'The registry is being cleaned up.'
    : !isWorkerWorkable(props.worker)
      ? 'This worker is not online.'
      : ''
)

function buildLink(build: WorkerRegistryBuild): string {
  return `/applications/${build.application.project.name}/${build.application.name}/builds?build=${build.task_id}`
}

function appLabel(build: WorkerRegistryBuild): string {
  return `${build.application.project.label} / ${build.application.label}`
}

async function onConfirmCleanup() {
  await cleanWorkerRegistry(props.worker.hostname)
  toast.success(`Cleaning up registry on ${props.worker.hostname}`)
  await props.loadWorkerStatus()
}
</script>

<template>
  <Card data-worker-registry-card>
    <CardHeader class="border-b">
      <CardTitle>
        <SectionTitle title="Build Registry" :size="4">
          <StateIndicator
            v-if="registryContainer && props.worker.report.knowledge === 'known'"
            v-bind="{ ...infraIndicator(registryContainer), label: registryContainer.status }"
            show-label
          />
          <Badge v-else-if="registryContainer" variant="outline">
            last seen {{ registryContainer.status }}
          </Badge>
          <Badge variant="secondary" class="ml-2" data-registry-count>
            {{ props.registry.images.length }}
            {{ props.registry.images.length === 1 ? 'image' : 'images' }}
          </Badge>
        </SectionTitle>
      </CardTitle>
      <CardAction>
        <ConfirmationButton
          :triggerText="props.registry.cleaning ? 'Cleaning...' : 'Clean up'"
          title="Clean up Registry"
          body="Removes unused images older than retention from this worker's registry and collects unused storage. Active builds wait until cleanup finishes."
          :description="props.worker.hostname"
          :icon="Eraser"
          :disabled="!!cleanReason"
          :disabledReason="cleanReason"
          :onConfirm="onConfirmCleanup"
        />
      </CardAction>
    </CardHeader>

    <CardContent class="space-y-5">
      <div>
        <Label>Registry Address</Label>
        <div class="mt-0.5 flex items-center gap-1.5 text-sm">
          <p class="font-mono text-muted-foreground break-all" data-registry-host>
            {{ props.registry.host }}
          </p>
          <CopyButton :text="props.registry.host" place="text" />
        </div>
      </div>

      <div v-if="props.registry.active_builds.length > 0" class="space-y-2" data-active-builds>
        <Label>Active Builds</Label>
        <div class="divide-y rounded-md border">
          <div
            v-for="build in props.registry.active_builds"
            :key="build.task_id"
            class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
            data-active-build
          >
            <div class="flex min-w-0 items-center gap-2">
              <StateIndicator v-bind="buildIndicator(build.status)" show-label />
              <RouterLink
                :to="buildLink(build)"
                :class="['truncate font-medium', ENTITY_LINK_CLASS]"
              >
                {{ appLabel(build) }}
              </RouterLink>
              <span v-if="buildCommitLabel(build)" class="font-mono text-muted-foreground">
                {{ buildCommitLabel(build) }}
              </span>
            </div>
            <span class="text-muted-foreground"
              >Build ID: <span class="font-mono">{{ build.task_id }}</span></span
            >
          </div>
        </div>
      </div>

      <div class="space-y-2">
        <Label>Stored Images</Label>
        <p
          v-if="props.registry.images.length === 0"
          class="text-sm text-muted-foreground"
          data-registry-empty
        >
          No images stored in this registry yet.
        </p>
        <div v-else class="divide-y rounded-md border">
          <div
            v-for="image in props.registry.images"
            :key="image.task_id"
            class="flex flex-col gap-1.5 px-3 py-2.5 text-xs sm:flex-row sm:items-center sm:justify-between"
            data-registry-image
          >
            <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <RouterLink :to="buildLink(image)" :class="['font-medium', ENTITY_LINK_CLASS]">
                {{ appLabel(image) }}
              </RouterLink>
              <span v-if="buildCommitLabel(image)" class="font-mono text-muted-foreground">
                <a
                  v-if="image.commit_url"
                  :href="image.commit_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  :class="['inline-flex items-center gap-1', ENTITY_LINK_CLASS]"
                >
                  {{ buildCommitLabel(image) }}
                  <ExternalLink class="size-3 shrink-0" />
                </a>
                <template v-else>{{ buildCommitLabel(image) }}</template>
              </span>
              <Badge
                v-if="image.deployed_on.length"
                variant="secondary"
                class="px-1.5 py-0 text-[10px]"
              >
                Deployed on {{ image.deployed_on.join(', ') }}
              </Badge>
            </div>
            <div class="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 text-muted-foreground">
              <span v-if="image.digest" :title="image.digest">
                Digest:
                <span class="font-mono">{{
                  image.digest.replace('sha256:', '').slice(0, 12)
                }}</span>
              </span>
              <span v-if="image.finished_at" class="tabular-nums">
                {{ formatDate(image.finished_at) }}
              </span>
            </div>
          </div>
        </div>
      </div>
    </CardContent>
  </Card>
</template>

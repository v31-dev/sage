<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { toast } from 'vue-sonner'
import { Activity, Hammer, RefreshCw, RotateCw, Trash, Wrench } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardAction,
  CardContent,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import CopyButton from '@/components/CopyButton.vue'
import PercentageBar from '@/components/PercentageBar.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import ResourceEventsButton from '@/components/ResourceEventsButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { TONES } from '@/lib/tone'
import { formatWorkerEventOption, workerEventDetails } from '@/lib/events'
import { pathIndicator, workerIndicator, workerReason } from '@/lib/indicators'
import { mbToGb, workerMetricSummary } from '@/lib/metrics'
import {
  deleteWorker,
  fetchWorkerEvents,
  isWorkerAddressable,
  rebootWorker,
  repairWorker,
  resyncWorker,
  type Worker,
  type WorkerStatus,
} from '@/services/api'
import EditWorkerButton from './EditWorkerButton.vue'

const props = defineProps<{
  worker: Worker
  loadWorkerStatus: () => Promise<void>
}>()

const router = useRouter()

const loadEvents = (afterId?: number) => fetchWorkerEvents(props.worker.hostname, afterId)

const status = computed(() => props.worker.view.status)
// Why the worker can't take an action in its status: being added, repaired or removed refuses every action, and a restart
// needs it online or not ready.
const NOT_NOW: Partial<Record<WorkerStatus, string>> = {
  offline: 'This worker is offline.',
  broken: 'This worker is broken.',
  checking: 'This worker is being checked.',
  adding: 'This worker is being added.',
  repairing: 'This worker is being repaired.',
  rebooting: 'This worker is restarting.',
  removing: 'This worker is being removed.',
}
const busyReason = computed(() =>
  ['adding', 'repairing', 'removing'].includes(status.value) ? NOT_NOW[status.value]! : ''
)
const deleteReason = computed(() => busyReason.value || props.worker.removal_refusal || '')
const resyncReason = computed(
  () =>
    busyReason.value ||
    (isWorkerAddressable(props.worker)
      ? ''
      : (NOT_NOW[status.value] ?? "This worker can't be reached."))
)
const restartReason = computed(() => NOT_NOW[status.value] ?? '')
const restartImpact = computed(() =>
  props.worker.containers.filter(
    ({ runtime }) =>
      runtime.knowledge !== 'known' ||
      ['running', 'paused', 'restarting'].includes(runtime.reading!.state)
  )
)
const repairReason = computed(() => {
  if (busyReason.value || props.worker.view.reason === 'replaced') return busyReason.value
  return status.value === 'broken'
    ? `Give a machine the name ${props.worker.hostname} in Tailscale first.`
    : "This worker doesn't need a repair."
})
const repairBody = computed(
  () =>
    "Sage uses the machine that has this worker's name in Tailscale now, in place of the one it had. A new machine starts empty: restore the volumes from their backups, then deploy. Turn the old machine off, as its applications run on there." +
    (props.worker.containers.some(container =>
      container.queued.some(request => request.operation === 'deploy')
    )
      ? ' A Deploy still waiting on this worker then runs by itself, on empty volumes if the machine is new.'
      : '')
)
const deleteBody = computed(() =>
  status.value === 'offline' || status.value === 'broken'
    ? `This worker is ${status.value}, so Sage cannot clean it up: it is removed from Sage only, and its VM has to be cleaned up by hand.`
    : ['owned_elsewhere', 'other_worker'].includes(props.worker.view.reason ?? '')
      ? "This worker's machine belongs to another worker or another Sage, so Sage leaves it alone: it is removed from Sage only."
      : 'Are you sure you want to delete this worker? Sage stops its services and removes its files from the VM; the VM itself is not deleted.' +
        (props.worker.kept_folders?.length === 0
          ? ''
          : ' Any data kept there of containers that are no longer in Sage is deleted too.')
)

const metrics = computed(() => workerMetricSummary(props.worker.metrics))

async function onConfirmDelete() {
  await deleteWorker(props.worker.hostname)
  toast.success(`Removing worker ${props.worker.hostname}`)
  router.push('/workers')
}

async function onConfirmRestart() {
  await rebootWorker(props.worker.hostname)
  toast.success(`Restarting worker ${props.worker.hostname}`)
  await props.loadWorkerStatus()
}

async function onConfirmRepair() {
  await repairWorker(props.worker.hostname)
  toast.success(`Repairing worker ${props.worker.hostname}`)
  await props.loadWorkerStatus()
}

async function onConfirmResync() {
  await resyncWorker(props.worker.hostname)
  toast.success(`Resyncing worker ${props.worker.hostname}`)
  await props.loadWorkerStatus()
}
</script>

<template>
  <Card>
    <CardHeader class="border-b">
      <CardTitle>
        <SectionTitle :title="props.worker.hostname" :size="3">
          <StateIndicator
            v-bind="workerIndicator(status, props.worker.view.reason)"
            :tooltip="workerReason(props.worker.view)"
            show-label
          />
          <StateIndicator
            v-if="props.worker.path"
            class="ml-2"
            v-bind="pathIndicator(props.worker.path)"
            show-label
          />
          <Badge
            v-if="props.worker.builds"
            variant="secondary"
            class="ml-2 gap-1"
            data-builds-badge
          >
            <Hammer class="size-3" />Builds
          </Badge>
        </SectionTitle>
      </CardTitle>
      <CardAction>
        <div class="flex items-center gap-1">
          <EditWorkerButton :worker="props.worker" :loadWorkerStatus="props.loadWorkerStatus" />
          <ConfirmationButton
            triggerText="Delete"
            title="Delete Worker"
            :body="deleteBody"
            :description="props.worker.hostname"
            :icon="Trash"
            icon-only
            destructive
            :disabled="!!deleteReason"
            :disabledReason="deleteReason"
            :onConfirm="onConfirmDelete"
          />
        </div>
      </CardAction>
    </CardHeader>

    <CardContent class="space-y-6">
      <p
        v-if="props.worker.removal_refusal"
        class="text-sm text-muted-foreground"
        data-removal-refusal
      >
        {{ props.worker.removal_refusal }}
      </p>

      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div>
          <Label>IP</Label>
          <div class="mt-0.5 flex items-center gap-1.5 text-sm">
            <p class="font-mono text-muted-foreground break-all">
              {{ props.worker.address || '-' }}
            </p>
            <CopyButton v-if="props.worker.address" :text="props.worker.address" place="text" />
          </div>
        </div>

        <div>
          <Label>Subdomain</Label>
          <p class="mt-0.5 font-mono text-sm text-muted-foreground">
            {{ props.worker.subdomain ?? '-' }}
          </p>
        </div>

        <div data-application-memory>
          <Label>Application Memory</Label>
          <template v-if="props.worker.memory">
            <p class="mt-0.5 text-sm text-muted-foreground">
              {{ mbToGb(props.worker.memory.applications_mb) }} GB
            </p>
            <p class="text-xs text-muted-foreground">
              {{ mbToGb(props.worker.memory.reserved_mb) }} GB kept for the host and Sage
            </p>
          </template>
          <p v-else class="mt-0.5 text-sm text-muted-foreground">-</p>
        </div>

        <div>
          <Label>Application Containers</Label>
          <p class="mt-0.5 text-sm text-muted-foreground">
            {{ props.worker.containers.length }}
          </p>
        </div>
      </div>

      <div
        class="grid grid-cols-1 gap-4 border-t pt-4 sm:grid-cols-2 lg:grid-cols-4"
        data-live-metrics
      >
        <div class="space-y-1.5">
          <Label>CPU</Label>
          <div v-if="metrics.cpu !== null" class="space-y-1">
            <PercentageBar :value="metrics.cpu" />
            <p class="text-xs text-muted-foreground">
              {{ metrics.cores !== null ? `${metrics.cores} cores` : '-' }}
            </p>
          </div>
          <p v-else class="text-sm text-muted-foreground">-</p>
        </div>

        <div class="space-y-1.5">
          <Label>Memory</Label>
          <div
            v-if="metrics.mem !== null && metrics.memTotal !== null && metrics.memTotal > 0"
            class="space-y-1"
          >
            <PercentageBar :value="(metrics.mem / metrics.memTotal) * 100" />
            <p class="text-xs text-muted-foreground">
              {{ metrics.mem }} / {{ metrics.memTotal }} GB
            </p>
          </div>
          <p v-else class="text-sm text-muted-foreground">-</p>
        </div>

        <div class="space-y-1.5">
          <Label>Disk</Label>
          <div
            v-if="metrics.disk !== null && metrics.diskTotal !== null && metrics.diskTotal > 0"
            class="space-y-1"
          >
            <PercentageBar :value="(metrics.disk / metrics.diskTotal) * 100" />
            <p class="text-xs text-muted-foreground">
              {{ metrics.disk }} / {{ metrics.diskTotal }} GB
            </p>
          </div>
          <p v-else class="text-sm text-muted-foreground">-</p>
        </div>

        <div class="space-y-1.5">
          <Label>Network</Label>
          <div class="space-y-0.5 text-sm">
            <p class="font-mono text-muted-foreground">
              <span class="text-chart-1">↓</span>
              {{ metrics.netRx !== null ? metrics.netRx : '-' }} Mbps
            </p>
            <p class="font-mono text-muted-foreground">
              <span class="text-chart-3">↑</span>
              {{ metrics.netTx !== null ? metrics.netTx : '-' }} Mbps
            </p>
          </div>
        </div>
      </div>
      <p v-if="props.worker.restart_required" :class="['text-sm font-medium', TONES.warning.text]">
        Restart this worker to finish applying system updates.
      </p>
      <p v-else-if="props.worker.restart_required === null" class="text-sm text-muted-foreground">
        Sage can’t tell whether system updates need a restart.
      </p>
    </CardContent>

    <CardFooter
      class="border-t flex flex-col md:flex-row justify-between items-center gap-2 md:gap-0"
    >
      <div class="flex w-full gap-1 md:w-auto">
        <ConfirmationButton
          triggerText="Resync"
          title="Resync Worker"
          body="Sets this worker up again. Its applications may be briefly unreachable."
          :description="props.worker.hostname"
          :icon="RefreshCw"
          :disabled="!!resyncReason"
          :disabledReason="resyncReason"
          triggerClass="flex-1 md:flex-initial"
          :onConfirm="onConfirmResync"
        />
        <ConfirmationButton
          triggerText="Repair"
          title="Repair Worker"
          :body="repairBody"
          :description="props.worker.hostname"
          :icon="Wrench"
          :disabled="!!repairReason"
          :disabledReason="repairReason"
          triggerClass="flex-1 md:flex-initial"
          :onConfirm="onConfirmRepair"
        />
        <ConfirmationButton
          :key="props.worker.hostname"
          triggerText="Restart"
          title="Restart Worker"
          body="This worker will briefly go offline. Any running containers on this worker will stop during the restart."
          :description="props.worker.hostname"
          :icon="RotateCw"
          :disabled="!!restartReason"
          :disabledReason="restartReason"
          triggerClass="flex-1 md:flex-initial"
          :onConfirm="onConfirmRestart"
        >
          <p v-if="props.worker.builds" class="text-sm">
            This worker’s image registry will also be unavailable.
          </p>
          <ul v-if="restartImpact.length" class="divide-y text-sm wrap-anywhere">
            <li v-for="container in restartImpact" :key="container.id" class="py-2">
              <span class="font-medium">
                {{ container.application.project.label }} / {{ container.application.label }}
              </span>
              <span v-if="container.runtime.knowledge !== 'known'" class="text-muted-foreground">
                (status unknown)
              </span>
              <div
                v-for="domain in container.domains"
                :key="domain.id"
                class="text-muted-foreground"
              >
                {{ domain.address ?? domain.name }}
              </div>
            </li>
          </ul>
          <p v-else class="text-sm">No application containers are running on this worker.</p>
        </ConfirmationButton>
      </div>
      <div class="flex w-full gap-1 md:w-auto">
        <ResourceEventsButton
          :key="props.worker.hostname"
          :title="`Event Logs · ${props.worker.hostname}`"
          :topic="`worker-events:${props.worker.hostname}`"
          :scope="`worker:${props.worker.hostname}`"
          :load="loadEvents"
          :format-option="formatWorkerEventOption"
          :details="workerEventDetails"
          class="flex-1 md:flex-initial"
        />
        <Button as-child size="sm" class="flex-1 md:flex-initial" variant="outline">
          <RouterLink :to="`/workers/${props.worker.hostname}/metrics`">
            <Activity />Metrics
          </RouterLink>
        </Button>
      </div>
    </CardFooter>
  </Card>
</template>

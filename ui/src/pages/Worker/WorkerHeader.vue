<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { toast } from 'vue-sonner'
import { Activity, Hammer, RefreshCw, RotateCw, Trash } from 'lucide-vue-next'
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
import { FieldGroup } from '@/components/ui/field'
import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group'
import { Label } from '@/components/ui/label'

import ConfirmationButton from '@/components/ConfirmationButton.vue'
import CopyButton from '@/components/CopyButton.vue'
import SettingField from '@/components/SettingField.vue'
import {
  certificateIndicator,
  infraIndicator,
  pathIndicator,
  tunnelIndicator,
  workerIndicator,
  workerReason,
} from '@/lib/indicators'
import { formatDate } from '@/lib/utils'
import {
  deleteWorker,
  rebootWorker,
  resyncWorker,
  type Indicator,
  type TunnelStatus,
  type Worker,
  type WorkerMetricsResponse,
} from '@/services/api'
import SectionTitle from '@/components/SectionTitle.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { useAppStore } from '@/stores/app'
import EditWorkerButton from './EditWorkerButton.vue'

interface Props {
  worker: Worker
  workerMetrics: WorkerMetricsResponse
  loadWorkerStatus: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})
const router = useRouter()
const appStore = useAppStore()

const status = computed(() => props.worker.view.status)
const restartable = computed(() => status.value === 'online' || status.value === 'not ready')
const deleteBody = computed(() =>
  status.value === 'offline'
    ? 'This worker is offline, so Sage cannot clean it up: it is removed from Sage only, and its VM has to be cleaned up by hand.'
    : 'Are you sure you want to delete this worker? Sage stops its services and removes its files from the VM; the VM itself is not deleted.'
)

const STACK_DESCRIPTIONS: Record<string, string> = {
  traefik: "Routes this worker's names to its containers.",
  vector: "Sends Traefik's and the applications' logs to the manager.",
  telegraf: "Sends the worker's metrics and its containers' state to the manager.",
  cloudflared: "This worker's own tunnel, which carries its public names.",
  'cloudflared-discovery': "The platform's tunnel, run on every worker, for discovery.",
  registry: 'Stores images built on this worker for applications to pull.',
}

interface StackDetail {
  indicator?: Indicator
  value: string
  copy?: string
}

const certificates = computed(() => [
  {
    id: 'worker',
    label: 'Worker certificate',
    description: "For this worker's internal and TCP names.",
    state: props.worker.certificates.worker,
  },
  {
    id: 'discovery',
    label: 'Discovery certificate',
    description: 'For internal discovery, shared by all workers.',
    state: props.worker.certificates.discovery,
  },
])

const stack = computed(() => {
  const details = appStore.info?.settings?.cloudflare.details
  const tunnel = (name: string, status: TunnelStatus | null): StackDetail => ({
    indicator: status ? tunnelIndicator(status) : undefined,
    value: status ? `${name} · ${status}` : name,
    copy: name,
  })
  const carried: Record<string, StackDetail | undefined> = {
    cloudflared: tunnel(props.worker.tunnel_name, props.worker.tunnel),
    'cloudflared-discovery': details
      ? tunnel(details.tunnel_name, details.tunnel_status)
      : undefined,
  }
  return props.worker.report.stack.map(([name, status]) => ({
    container: { name, status },
    detail: carried[name],
  }))
})

function goToMetrics() {
  router.push(`/workers/${props.worker.hostname}/metrics`)
}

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
            :disabled="
              status === 'removing' || status === 'adding' || props.worker.removal_refusal !== null
            "
            :onConfirm="onConfirmDelete"
          />
        </div>
      </CardAction>
    </CardHeader>

    <CardContent class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-7">
      <p
        v-if="props.worker.removal_refusal"
        class="text-sm text-muted-foreground md:col-span-2 lg:col-span-7"
        data-removal-refusal
      >
        {{ props.worker.removal_refusal }}
      </p>

      <div>
        <Label>IP</Label>
        <p class="text-sm text-muted-foreground font-mono break-all">
          {{ props.workerMetrics.meta.ip || props.worker.address || '-' }}
        </p>
      </div>

      <div>
        <Label>Subdomain</Label>
        <p class="text-sm text-muted-foreground font-mono">{{ props.worker.subdomain ?? '-' }}</p>
      </div>

      <div>
        <Label>CPU Cores</Label>
        <p class="text-sm text-muted-foreground">
          {{ props.workerMetrics.meta.cpu_cores }}
        </p>
      </div>

      <div>
        <Label>Memory</Label>
        <p class="text-sm text-muted-foreground">{{ props.workerMetrics.meta.mem_total_mb }} MB</p>
      </div>

      <div data-application-memory>
        <Label>Application Memory</Label>
        <template v-if="props.worker.memory">
          <p class="text-sm text-muted-foreground">{{ props.worker.memory.applications_mb }} MB</p>
          <p class="text-xs text-muted-foreground">
            {{ props.worker.memory.reserved_mb }} MB kept for the host and Sage
          </p>
        </template>
        <p v-else class="text-sm text-muted-foreground">-</p>
      </div>

      <div>
        <Label>Disk</Label>
        <p class="text-sm text-muted-foreground">{{ props.workerMetrics.meta.disk_total_gb }} GB</p>
      </div>

      <div>
        <Label>Application Containers</Label>
        <p class="text-sm text-muted-foreground">
          {{ props.worker.containers.length }}
        </p>
      </div>

      <div class="md:col-span-2 lg:col-span-7">
        <Label>Certificates</Label>
        <FieldGroup class="mt-3 gap-5">
          <SettingField
            v-for="certificate in certificates"
            :id="`certificate-${certificate.id}`"
            :key="certificate.id"
            :label="certificate.label"
            :description="certificate.description"
            :error="certificate.state.error ?? undefined"
            :data-certificate="certificate.id"
          >
            <div class="flex flex-col items-start gap-2">
              <StateIndicator v-bind="certificateIndicator(certificate.state)" show-label />
              <p
                v-if="
                  certificate.state.covered && certificate.state.synced && certificate.state.expiry
                "
                class="text-sm text-muted-foreground"
              >
                Valid until {{ formatDate(certificate.state.expiry) }}
              </p>
            </div>
          </SettingField>
        </FieldGroup>
      </div>

      <div class="md:col-span-2 lg:col-span-7">
        <Label>Stack</Label>
        <FieldGroup v-if="stack.length" class="mt-3 gap-5">
          <SettingField
            v-for="{ container, detail } in stack"
            :id="`stack-${container.name}`"
            :key="container.name"
            :label="container.name"
            :description="STACK_DESCRIPTIONS[container.name]"
            data-stack
          >
            <div class="flex flex-col items-start gap-2">
              <StateIndicator
                v-if="props.worker.report.knowledge === 'known'"
                v-bind="{ ...infraIndicator(container), label: container.status }"
                show-label
              />
              <Badge v-else variant="outline">last seen {{ container.status }}</Badge>
              <InputGroup v-if="detail">
                <InputGroupAddon v-if="detail.indicator">
                  <StateIndicator v-bind="detail.indicator" />
                </InputGroupAddon>
                <InputGroupInput
                  :id="`stack-${container.name}`"
                  :model-value="detail.value"
                  readonly
                />
                <InputGroupAddon v-if="detail.copy" align="inline-end">
                  <CopyButton compact :text="detail.copy" />
                </InputGroupAddon>
              </InputGroup>
            </div>
          </SettingField>
        </FieldGroup>
        <p v-else class="text-sm text-muted-foreground">Not reported yet.</p>
      </div>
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
          :disabled="status === 'removing' || status === 'adding'"
          triggerClass="flex-1 md:flex-initial"
          :onConfirm="onConfirmResync"
        />
        <ConfirmationButton
          triggerText="Restart"
          title="Restart Worker"
          body="Are you sure you want to restart this worker? It will reboot and briefly go offline."
          :description="props.worker.hostname"
          :icon="RotateCw"
          :disabled="!restartable"
          triggerClass="flex-1 md:flex-initial"
          :onConfirm="onConfirmRestart"
        />
      </div>
      <Button size="sm" class="w-full md:w-auto" variant="outline" @click="goToMetrics">
        <Activity />Metrics
      </Button>
    </CardFooter>
  </Card>
</template>

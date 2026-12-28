<script setup lang="ts">
import { computed } from 'vue'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import CopyButton from '@/components/CopyButton.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import {
  certificateIndicator,
  platformCopyIndicator,
  stackServiceIndicator,
  tunnelIndicator,
} from '@/lib/indicators'
import { formatDate } from '@/lib/utils'
import type { TunnelStatus, Worker } from '@/services/api'
import { useAppStore } from '@/stores/app'

const props = defineProps<{ worker: Worker }>()
const appStore = useAppStore()

const STACK_DESCRIPTIONS: Record<string, string> = {
  traefik: "Routes this worker's names to its containers.",
  vector: "Sends Traefik's and the applications' logs to the manager.",
  telegraf: "Sends the worker's metrics and its containers' state to the manager.",
  cloudflared: "This worker's own tunnel, which carries its public names.",
  'cloudflared-discovery': "The platform's tunnel, run on every worker, for discovery.",
  registry: 'Stores images built on this worker for applications to pull.',
}

interface TunnelDetail {
  name: string
  status: TunnelStatus | null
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

const backup = computed(() => props.worker.platform_backup)

const stack = computed(() => {
  const details = appStore.info?.settings?.cloudflare.details
  const carried: Record<string, TunnelDetail | undefined> = {
    cloudflared: { name: props.worker.tunnel_name, status: props.worker.tunnel },
    'cloudflared-discovery': details
      ? { name: details.tunnel_name, status: details.tunnel_status }
      : undefined,
  }
  return props.worker.report.stack.map(([name, status]) => ({
    container: { name, status },
    tunnel: carried[name],
  }))
})
</script>

<template>
  <Card data-worker-stack-card>
    <CardHeader class="border-b">
      <CardTitle>
        <SectionTitle title="Infrastructure & Certificates" :size="4" />
      </CardTitle>
    </CardHeader>

    <CardContent class="space-y-6">
      <div class="space-y-3">
        <Label>Services</Label>
        <div v-if="stack.length" class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div
            v-for="{ container, tunnel } in stack"
            :key="container.name"
            class="flex flex-col gap-2 rounded-lg border bg-muted/20 p-3"
            data-stack
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="truncate font-mono text-sm font-medium" data-stack-name>
                {{ container.name }}
              </span>
              <div class="flex shrink-0 items-center gap-1.5">
                <StateIndicator
                  v-if="props.worker.report.knowledge === 'known'"
                  v-bind="stackServiceIndicator(container, tunnel?.status)"
                  :tooltip="
                    tunnel?.status
                      ? `Container ${container.status} · Tunnel ${tunnel.status}`
                      : undefined
                  "
                  show-label
                />
                <template v-else>
                  <Badge variant="outline">last seen {{ container.status }}</Badge>
                  <StateIndicator
                    v-if="tunnel?.status"
                    v-bind="{ ...tunnelIndicator(tunnel.status), label: tunnel.status }"
                    :tooltip="`Tunnel ${tunnel.status}`"
                    show-label
                  />
                </template>
              </div>
            </div>

            <p v-if="STACK_DESCRIPTIONS[container.name]" class="text-xs text-muted-foreground">
              {{ STACK_DESCRIPTIONS[container.name] }}
            </p>

            <div
              v-if="tunnel"
              class="mt-auto flex items-center justify-between gap-2 rounded-md bg-muted/60 px-2 py-1 text-xs"
              data-tunnel-detail
            >
              <span class="truncate font-mono text-muted-foreground" :title="tunnel.name">
                {{ tunnel.name }}
              </span>
              <CopyButton compact :text="tunnel.name" class="shrink-0" />
            </div>
          </div>
        </div>
        <p v-else class="text-sm text-muted-foreground">Not reported yet.</p>
      </div>

      <div class="space-y-3 border-t pt-5">
        <Label>Certificates</Label>
        <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
          <div
            v-for="certificate in certificates"
            :key="certificate.id"
            class="flex flex-col gap-1.5 rounded-lg border bg-muted/20 p-3"
            :data-certificate="certificate.id"
          >
            <div class="flex items-center justify-between gap-2">
              <span class="text-sm font-medium">{{ certificate.label }}</span>
              <StateIndicator
                v-bind="certificateIndicator(certificate.state)"
                show-label
                class="shrink-0"
              />
            </div>
            <p class="text-xs text-muted-foreground">{{ certificate.description }}</p>
            <p
              v-if="
                certificate.state.covered && certificate.state.synced && certificate.state.expiry
              "
              class="text-xs text-muted-foreground tabular-nums"
            >
              Valid until {{ formatDate(certificate.state.expiry) }}
            </p>
            <p v-if="certificate.state.error" class="text-xs text-destructive">
              {{ certificate.state.error }}
            </p>
          </div>
        </div>
      </div>

      <div class="space-y-3 border-t pt-5">
        <Label>Platform backup</Label>
        <div class="flex flex-col gap-1.5 rounded-lg border bg-muted/20 p-3" data-platform-backup>
          <div class="flex items-center justify-between gap-2">
            <span class="text-sm font-medium tabular-nums">
              {{ backup?.taken_at ? formatDate(backup.taken_at) : 'None known' }}
            </span>
            <Badge v-if="backup && props.worker.ssh !== 'reachable'" variant="outline">
              last seen
            </Badge>
            <StateIndicator
              v-else
              v-bind="platformCopyIndicator(backup)"
              show-label
              class="shrink-0"
            />
          </div>
          <p class="text-xs text-muted-foreground">
            Sage's configuration, to restore from if Sage is lost.
          </p>
          <p v-if="backup?.error" class="text-xs text-destructive">{{ backup.error }}</p>
        </div>
      </div>
    </CardContent>
  </Card>
</template>

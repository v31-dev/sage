<script setup lang="ts">
import { computed } from 'vue'
import { Hammer } from '@lucide/vue'
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import PercentageBar from '@/components/PercentageBar.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { pathIndicator, workerIndicator, workerReason } from '@/lib/indicators'
import { workerMetricSummary } from '@/lib/metrics'
import { type WorkerListItem } from '@/services/api'

const props = defineProps<{ worker: WorkerListItem }>()

const metrics = computed(() => workerMetricSummary(props.worker.metrics))
const reason = computed(() => workerReason(props.worker.view))

const share = (used: number | null, total: number | null) =>
  used !== null && total ? (used / total) * 100 : null

// Each resource's load as a bar with its reading beside it; a dash while the worker has no recent minute.
const resources = computed(() => {
  const { cpu, cores, mem, memTotal, disk, diskTotal } = metrics.value
  return [
    {
      label: 'CPU',
      percent: cpu,
      reading:
        cpu === null ? '-' : `${Math.round(cpu)}%${cores !== null ? ` · ${cores} cores` : ''}`,
    },
    {
      label: 'Memory',
      percent: share(mem, memTotal),
      reading: mem !== null && memTotal ? `${mem} / ${memTotal} GB` : '-',
    },
    {
      label: 'Disk',
      percent: share(disk, diskTotal),
      reading: disk !== null && diskTotal ? `${disk} / ${diskTotal} GB` : '-',
    },
  ]
})

const containers = computed(() => {
  const count = props.worker.report.knowledge === 'known' ? props.worker.report.containers : null
  return count === null ? '- containers' : `${count} ${count === 1 ? 'container' : 'containers'}`
})
</script>

<template>
  <RouterLink :to="`/workers/${props.worker.hostname}`" class="block h-full">
    <Card class="flex h-full flex-col gap-4 transition-shadow hover:shadow-lg">
      <CardHeader class="border-b [.border-b]:pb-4">
        <CardTitle>
          <SectionTitle :title="props.worker.hostname">
            <StateIndicator
              v-bind="workerIndicator(props.worker.view.status, props.worker.view.reason)"
              show-label
            />
            <StateIndicator
              v-if="props.worker.path && props.worker.path !== 'direct'"
              class="ml-2"
              v-bind="pathIndicator(props.worker.path)"
              show-label
              data-path
            />
            <span
              v-if="props.worker.builds"
              class="ml-2 inline-flex text-muted-foreground"
              role="img"
              title="Builds application images"
              aria-label="Builds application images"
              data-builds-badge
            >
              <Hammer class="size-3.5" />
            </span>
          </SectionTitle>
        </CardTitle>
        <CardDescription class="text-xs" data-identity>
          IP <span class="font-mono">{{ props.worker.address ?? '-' }}</span> · Subdomain
          <span class="font-mono" data-subdomain>{{ props.worker.subdomain ?? '-' }}</span>
        </CardDescription>
        <p v-if="reason" class="text-xs text-muted-foreground" data-reason>{{ reason }}</p>
      </CardHeader>

      <CardContent class="flex-1">
        <dl
          class="grid grid-cols-[max-content_minmax(0,1fr)_minmax(6rem,max-content)] items-center gap-x-3 gap-y-2.5 text-xs"
          data-resources
        >
          <template v-for="resource in resources" :key="resource.label">
            <dt class="text-muted-foreground">{{ resource.label }}</dt>
            <dd>
              <PercentageBar v-if="resource.percent !== null" :value="resource.percent" bare />
              <div v-else class="h-1.5 rounded-full bg-muted" />
            </dd>
            <dd class="text-right tabular-nums text-muted-foreground" data-reading>
              {{ resource.reading }}
            </dd>
          </template>
        </dl>
      </CardContent>

      <CardFooter
        class="justify-between border-t text-xs text-muted-foreground [.border-t]:pt-4"
        data-footer
      >
        <span data-containers>{{ containers }}</span>
        <span class="font-mono" data-network>
          <span class="text-chart-1">↓</span> {{ metrics.netRx ?? '-' }}
          <span class="text-chart-3">↑</span> {{ metrics.netTx ?? '-' }} Mbps
        </span>
      </CardFooter>
    </Card>
  </RouterLink>
</template>

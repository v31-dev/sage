<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { Boxes, Globe, HardDriveDownload, Layers3, Rocket, Server } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import StateIndicator from '@/components/StateIndicator.vue'
import { containerIndicator, domainIndicator, workerIndicator } from '@/lib/indicators'
import { TONES } from '@/lib/tone'
import { formatDateStringAgo } from '@/lib/utils'
import type {
  ContainerHeadline,
  DomainStatus,
  HomeSummary,
  IndicatorState,
  WorkerStatus,
} from '@/services/api'

const props = defineProps<{
  summary: HomeSummary
}>()

function stateCounts<State extends string>(counts: Record<State | 'total', number>) {
  return Object.entries(counts).filter(
    ([state, count]) => state !== 'total' && Number(count) > 0
  ) as [State, number][]
}

const workerCounts = computed(() => stateCounts<WorkerStatus>(props.summary.workers))
const containerCounts = computed(() => stateCounts<ContainerHeadline>(props.summary.containers))
const domainCounts = computed(() => stateCounts<DomainStatus>(props.summary.domains))

// How many containers are in a state of the indicator's: the bar is busy or amber from them.
const containersIn = (state: IndicatorState) =>
  containerCounts.value.reduce(
    (total, [status, count]) => total + (containerIndicator(status).state === state ? count : 0),
    0
  )

function ratio(part: number, total: number) {
  return total > 0 ? (part / total) * 100 : 0
}

function healthBarClass(errorCount: number, transitionCount: number, warningCount = 0) {
  if (errorCount > 0) return TONES.error.bar
  if (transitionCount > 0) return TONES.info.bar
  if (warningCount > 0) return TONES.warning.bar
  return TONES.success.bar
}
</script>

<template>
  <div class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
    <!-- Workers -->
    <RouterLink to="/workers" class="block">
      <Card class="h-full gap-4 transition-colors hover:border-primary/40">
        <CardHeader class="flex flex-row items-center justify-between">
          <CardTitle class="text-sm font-medium text-muted-foreground">Workers</CardTitle>
          <Server class="size-4 text-muted-foreground" />
        </CardHeader>
        <CardContent class="space-y-3">
          <div class="flex items-baseline gap-2">
            <span class="text-3xl font-semibold tabular-nums">
              {{ props.summary.workers.online }}
            </span>
            <span class="text-sm text-muted-foreground">
              of {{ props.summary.workers.total }} online
            </span>
          </div>
          <Progress
            class="h-1.5 bg-muted"
            :class="
              healthBarClass(
                props.summary.workers.offline + props.summary.workers.broken,
                props.summary.workers.total -
                  props.summary.workers.online -
                  props.summary.workers.offline -
                  props.summary.workers.broken -
                  props.summary.workers['not ready'],
                props.summary.workers['not ready']
              )
            "
            :model-value="ratio(props.summary.workers.online, props.summary.workers.total)"
          />
          <div class="flex flex-wrap gap-1.5">
            <StateIndicator
              v-for="[status, count] in workerCounts"
              :key="status"
              v-bind="workerIndicator(status)"
              :label="`${count} ${workerIndicator(status).label}`"
              show-label
            />
            <Badge v-if="!props.summary.workers.total" variant="secondary">No workers</Badge>
          </div>
        </CardContent>
      </Card>
    </RouterLink>

    <!-- Projects & Apps -->
    <RouterLink to="/applications" class="block">
      <Card class="h-full gap-4 transition-colors hover:border-primary/40">
        <CardHeader class="flex flex-row items-center justify-between">
          <CardTitle class="text-sm font-medium text-muted-foreground">
            Projects &amp; Apps
          </CardTitle>
          <Layers3 class="size-4 text-muted-foreground" />
        </CardHeader>
        <CardContent class="space-y-3">
          <div class="flex items-baseline gap-2">
            <span class="text-3xl font-semibold tabular-nums">
              {{ props.summary.applications }}
            </span>
            <span class="text-sm text-muted-foreground">
              apps in {{ props.summary.projects }} projects
            </span>
          </div>
          <div class="flex items-center gap-1.5 text-xs text-muted-foreground">
            <Rocket class="size-3.5" />
            <span>Deployments in last 24h</span>
          </div>
          <div class="flex flex-wrap gap-1.5">
            <Badge variant="outline" :class="TONES.success.chip">
              {{ props.summary.deploys.succeeded }} succeeded
            </Badge>
            <Badge variant="outline" :class="props.summary.deploys.failed ? TONES.error.chip : ''">
              {{ props.summary.deploys.failed }} failed
            </Badge>
          </div>
        </CardContent>
      </Card>
    </RouterLink>

    <!-- Containers -->
    <Card class="h-full gap-4">
      <CardHeader class="flex flex-row items-center justify-between">
        <CardTitle class="text-sm font-medium text-muted-foreground">Containers</CardTitle>
        <Boxes class="size-4 text-muted-foreground" />
      </CardHeader>
      <CardContent class="space-y-3">
        <div class="flex items-baseline gap-2">
          <span class="text-3xl font-semibold tabular-nums">
            {{ props.summary.containers.active }}
          </span>
          <span class="text-sm text-muted-foreground">
            of {{ props.summary.containers.total }} active
          </span>
        </div>
        <Progress
          class="h-1.5 bg-muted"
          :class="
            healthBarClass(
              props.summary.containers.error,
              containersIn('busy'),
              containersIn('warning')
            )
          "
          :model-value="ratio(props.summary.containers.active, props.summary.containers.total)"
        />
        <div class="flex flex-wrap gap-1.5">
          <StateIndicator
            v-for="[status, count] in containerCounts"
            :key="status"
            v-bind="containerIndicator(status)"
            :label="`${count} ${containerIndicator(status).label}`"
            show-label
          />
          <Badge v-if="!props.summary.containers.total" variant="secondary">No containers</Badge>
        </div>
      </CardContent>
    </Card>

    <!-- Domains -->
    <RouterLink to="/domains" class="block">
      <Card class="h-full gap-4 transition-colors hover:border-primary/40">
        <CardHeader class="flex flex-row items-center justify-between">
          <CardTitle class="text-sm font-medium text-muted-foreground">Domains</CardTitle>
          <Globe class="size-4 text-muted-foreground" />
        </CardHeader>
        <CardContent class="space-y-3">
          <div class="flex items-baseline gap-2">
            <span class="text-3xl font-semibold tabular-nums">
              {{ props.summary.domains.synced }}
            </span>
            <span class="text-sm text-muted-foreground">
              of {{ props.summary.domains.total }} synced
            </span>
          </div>
          <Progress
            class="h-1.5 bg-muted"
            :class="
              healthBarClass(
                props.summary.domains.error,
                props.summary.domains.syncing,
                props.summary.domains.pending
              )
            "
            :model-value="ratio(props.summary.domains.synced, props.summary.domains.total)"
          />
          <div class="flex flex-wrap gap-1.5">
            <StateIndicator
              v-for="[status, count] in domainCounts"
              :key="status"
              v-bind="domainIndicator(status)"
              :label="`${count} ${domainIndicator(status).label}`"
              show-label
            />
            <Badge v-if="!props.summary.domains.total" variant="secondary">No domains</Badge>
          </div>
        </CardContent>
      </Card>
    </RouterLink>

    <!-- Backups -->
    <RouterLink to="/backups" class="block">
      <Card class="h-full gap-4 transition-colors hover:border-primary/40">
        <CardHeader class="flex flex-row items-center justify-between">
          <CardTitle class="text-sm font-medium text-muted-foreground">Backups</CardTitle>
          <HardDriveDownload class="size-4 text-muted-foreground" />
        </CardHeader>
        <CardContent class="space-y-3">
          <div class="flex items-baseline gap-2">
            <span class="text-3xl font-semibold tabular-nums">
              {{ props.summary.backups.platform + props.summary.backups.application }}
            </span>
            <span class="text-sm text-muted-foreground">
              stored • {{ props.summary.backups.since }} in last 24h
            </span>
          </div>
          <div class="flex flex-wrap gap-1.5">
            <Badge variant="secondary">{{ props.summary.backups.platform }} platform</Badge>
            <Badge variant="secondary">
              {{ props.summary.backups.application }} volume archives
            </Badge>
          </div>
          <div class="text-xs text-muted-foreground">
            <span v-if="props.summary.backups.latest_at">
              Last backup {{ formatDateStringAgo(props.summary.backups.latest_at) }}
            </span>
            <span v-else>No backups yet</span>
          </div>
        </CardContent>
      </Card>
    </RouterLink>
  </div>
</template>

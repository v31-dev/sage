<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import NewMark from '@/components/NewMark.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import TaskLogs from '@/components/TaskLogs.vue'
import { useNewRows } from '@/composables/useNewRows'
import { useWatchedState } from '@/composables/useWatchedState'
import { buildIndicator } from '@/lib/indicators'
import { formatDate } from '@/lib/utils'
import {
  buildCommitLabel,
  buildHeading,
  fetchApplicationBuilds,
  type ApplicationBuildsResponse,
  type Build,
} from '@/services/api'
import { duration } from '@/lib/tasks'
import BuildSummaryCard from './BuildSummaryCard.vue'

const route = useRoute()
const router = useRouter()
const project = computed(() => String(route.params.projectId))
const application = computed(() => String(route.params.appId))

// The running builds whose Cancel was asked, until they end.
const cancelling = ref(new Set<string>())
const selectedTaskId = ref('')

const builds = computed(() => (state.value ? [...state.value.active, ...state.value.finished] : []))
const selected = computed(
  () =>
    builds.value.find(build => build.task_id === selectedTaskId.value) ?? builds.value[0] ?? null
)
const requestedBuild = computed(() =>
  typeof route.query.build === 'string' ? route.query.build : ''
)
const missingRequested = computed(
  () =>
    !!requestedBuild.value &&
    builds.value.length > 0 &&
    !builds.value.some(build => build.task_id === requestedBuild.value)
)

const isCancelling = (build: Build) => cancelling.value.has(build.task_id)
const indicator = (build: Build) =>
  buildIndicator(isCancelling(build) ? 'cancelling' : build.status)

function buildWhen(build: Build) {
  const ts = build.started_at ?? build.queued_at
  return ts ? formatDate(ts) : ''
}

function optionLabel(build: Build) {
  const stateLabel = indicator(build).label
  const commit = buildCommitLabel(build)
  const when = buildWhen(build)
  const deployed = build.deployed_on.length ? 'Deployed' : ''
  return [stateLabel, commit || build.task_id, when, build.worker, deployed]
    .filter(Boolean)
    .join(' · ')
}

function syncSelection(nextBuilds: Build[], preferQuery = false) {
  const requested = requestedBuild.value
  if (preferQuery && requested && nextBuilds.some(build => build.task_id === requested)) {
    selectedTaskId.value = requested
    return
  }
  if (selectedTaskId.value && nextBuilds.some(build => build.task_id === selectedTaskId.value)) {
    return
  }
  selectedTaskId.value = nextBuilds[0]?.task_id ?? ''
}

const {
  data: state,
  loading: isLoading,
  error,
  notFound: isNotFound,
} = useWatchedState<ApplicationBuildsResponse>({
  topic: () => `builds:${project.value}/${application.value}`,
  load: () => fetchApplicationBuilds(project.value, application.value),
  trackNotFound: true,
  errorMessage: 'Failed to load builds',
  onState: (next, firstLoad) => {
    const running = new Set(next.active.map(build => build.task_id))
    cancelling.value = new Set([...cancelling.value].filter(id => running.has(id)))
    syncSelection([...next.active, ...next.finished], firstLoad)
  },
})

// The builds that came while the page was open, marked until chosen.
const { isNew, unnoticed, notice } = useNewRows(
  () => (state.value ? builds.value.map(build => build.task_id) : null),
  () => selected.value?.task_id ?? ''
)

watch([project, application], () => {
  cancelling.value = new Set()
  selectedTaskId.value = ''
})

function onSelect(value: unknown) {
  if (typeof value !== 'string') return
  selectedTaskId.value = value
  router.replace({ query: { ...route.query, build: value } })
}

watch(
  () => route.query.build,
  requested => {
    if (
      typeof requested === 'string' &&
      requested !== selectedTaskId.value &&
      builds.value.some(build => build.task_id === requested)
    ) {
      selectedTaskId.value = requested
    }
  }
)

function onCancelled(build: Build | null, outcome: 'removed' | 'cancelling') {
  if (!build) return
  if (outcome === 'cancelling') {
    cancelling.value = new Set([...cancelling.value, build.task_id])
  } else if (state.value) {
    const active = state.value.active.filter(each => each.task_id !== build.task_id)
    state.value = { ...state.value, active }
    syncSelection([...active, ...state.value.finished])
  }
}
</script>

<template>
  <PageShell full-height>
    <PageState v-if="isLoading" kind="loading" title="Loading builds..." />

    <PageState
      v-else-if="isNotFound"
      kind="notFound"
      title="Application not found"
      action-label="Back to Applications"
      action-to="/applications"
    />

    <PageState v-else-if="error" kind="error" title="Failed to load builds" :description="error" />

    <PageState v-else-if="!builds.length" kind="empty" title="No builds yet" />

    <template v-else-if="selected">
      <p v-if="missingRequested" class="text-xs text-muted-foreground" data-build-missing>
        That build is no longer in history; showing the latest build instead.
      </p>

      <!-- Mobile / tablet build selector (< lg) -->
      <div class="flex lg:hidden">
        <Select
          :model-value="selected.task_id"
          @update:model-value="onSelect"
          @update:open="open => open && notice()"
        >
          <SelectTrigger id="build-select" class="w-full" aria-label="Build" data-build-select>
            <SelectValue placeholder="Select build" />
            <NewMark v-if="unnoticed" dot class="ml-auto" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem
              v-for="build in builds"
              :key="build.task_id"
              :value="build.task_id"
              :data-build-option="build.task_id"
            >
              {{ optionLabel(build) }}
              <template v-if="isNew(build.task_id)" #trailing><NewMark /></template>
            </SelectItem>
          </SelectContent>
        </Select>
      </div>

      <div class="flex min-h-0 flex-1 gap-4">
        <!-- Desktop build list (lg+) -->
        <Card class="hidden w-80 shrink-0 flex-col gap-0 overflow-hidden py-0 lg:flex">
          <div class="border-b px-3 py-2 text-xs font-medium text-muted-foreground">
            Builds ({{ builds.length }})
          </div>
          <div class="flex-1 divide-y overflow-y-auto" data-build-list>
            <RouterLink
              v-for="build in builds"
              :key="build.task_id"
              :to="{ query: { ...route.query, build: build.task_id } }"
              replace
              :data-build-item="build.task_id"
              :class="[
                'flex w-full cursor-pointer flex-col gap-1 px-3 py-2.5 text-left transition-colors hover:bg-muted/50',
                selected.task_id === build.task_id ? 'bg-muted' : '',
              ]"
            >
              <div class="flex min-w-0 items-center gap-2">
                <StateIndicator v-bind="indicator(build)" />
                <span class="min-w-0 break-words font-mono text-xs font-medium">
                  {{ buildHeading(build) }}
                </span>
                <span class="ml-auto flex shrink-0 items-center gap-1">
                  <NewMark v-if="isNew(build.task_id)" />
                  <Badge
                    v-if="build.deployed_on.length"
                    variant="secondary"
                    class="px-1.5 py-0 text-[10px]"
                    data-deployed-badge
                  >
                    Deployed
                  </Badge>
                </span>
              </div>
              <div
                class="flex items-center justify-between gap-2 pl-5 text-xs text-muted-foreground"
              >
                <span class="truncate">
                  {{ build.worker
                  }}<template v-if="build.started_at && build.finished_at">
                    · {{ duration(build.started_at, build.finished_at) }}
                  </template>
                </span>
                <span v-if="buildWhen(build)" class="shrink-0 tabular-nums">
                  {{ buildWhen(build) }}
                </span>
              </div>
            </RouterLink>
          </div>
        </Card>

        <!-- Selected build details and logs -->
        <div class="flex min-h-0 min-w-0 flex-1 flex-col gap-4">
          <BuildSummaryCard
            :project="project"
            :application="application"
            :applicationLabel="state?.application.label ?? application"
            :build="selected"
            :cancelling="isCancelling(selected)"
            @cancelled="outcome => onCancelled(selected, outcome)"
          />

          <TaskLogs
            :key="selected.task_id"
            :taskId="selected.task_id"
            compact
            class="min-h-0 flex-1"
          />
        </div>
      </div>
    </template>
  </PageShell>
</template>

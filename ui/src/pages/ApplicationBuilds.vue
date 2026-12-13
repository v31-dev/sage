<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ExternalLink } from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import { Card, CardAction, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import CancelBuildButton from '@/components/CancelBuildButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import TaskLogs from '@/components/TaskLogs.vue'
import type { APIError } from '@/lib/api'
import { TONES } from '@/lib/tone'
import { watchState } from '@/lib/updates'
import { formatDate } from '@/lib/utils'
import {
  buildCommitLabel,
  fetchApplicationBuilds,
  isBuildActive,
  type ApplicationBuildsResponse,
  type Build,
} from '@/services/api'
import { duration } from '@/pages/Tasks/times'
import { useAppStore } from '@/stores/app'

const route = useRoute()
const router = useRouter()
const appStore = useAppStore()
const project = route.params.projectId as string
const application = route.params.appId as string

const state = ref<ApplicationBuildsResponse | null>(null)
const isLoading = ref(true)
const error = ref('')
const isNotFound = ref(false)
// The running builds whose Cancel was asked, until they end.
const cancelling = ref(new Set<string>())
const selectedTaskId = ref('')
let stop: (() => void) | undefined

const link =
  'underline decoration-muted-foreground/50 underline-offset-4 hover:decoration-foreground'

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
const cancellable = (build: Build) => isBuildActive(build) && !isCancelling(build)
const indicator = (build: Build) =>
  appStore.buildIndicator(isCancelling(build) ? 'cancelling' : build.status)

function buildHeading(build: Build) {
  return buildCommitLabel(build) || (build.status === 'queued' ? 'Queued build' : build.task_id)
}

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

function times(build: Build) {
  const shown: { label: string; value: string }[] = []
  if (build.status === 'queued' && build.queued_at)
    shown.push({ label: 'Queued', value: formatDate(build.queued_at) })
  if (build.started_at) shown.push({ label: 'Started', value: formatDate(build.started_at) })
  if (build.started_at && build.finished_at)
    shown.push({ label: 'Duration', value: duration(build.started_at, build.finished_at) })
  return shown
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

function show(next: ApplicationBuildsResponse) {
  const firstLoad = state.value === null
  state.value = next
  error.value = ''
  isNotFound.value = false
  const running = new Set(next.active.map(build => build.task_id))
  cancelling.value = new Set([...cancelling.value].filter(id => running.has(id)))
  syncSelection([...next.active, ...next.finished], firstLoad)
}

function showNotFound() {
  state.value = null
  isNotFound.value = true
}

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

onMounted(async () => {
  const watch = watchState(
    `builds:${project}/${application}`,
    () => fetchApplicationBuilds(project, application),
    show,
    showNotFound
  )
  stop = watch.stop
  try {
    await watch.first
  } catch (err) {
    const status = (err as APIError).status
    if (status === 404) {
      showNotFound()
    } else {
      error.value = err instanceof Error ? err.message : 'Failed to load builds'
    }
  } finally {
    isLoading.value = false
  }
})
onUnmounted(() => stop?.())
</script>

<template>
  <main class="flex flex-col flex-1 overflow-hidden px-2 sm:px-4 py-4 relative">
    <div class="flex flex-col flex-1 min-h-0 max-w-7xl w-full mx-auto gap-4">
      <div v-if="isLoading" class="absolute inset-0 z-50 flex items-center justify-center">
        <div class="flex flex-col items-center gap-4">
          <Spinner />
          <p class="text-sm text-muted-foreground">Loading builds...</p>
        </div>
      </div>

      <Card v-else-if="isNotFound">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="text-muted-foreground text-lg">Application not found</p>
        </CardContent>
      </Card>

      <Card v-else-if="error">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="text-muted-foreground text-lg">Failed to load builds</p>
          <p class="text-sm text-muted-foreground">{{ error }}</p>
        </CardContent>
      </Card>

      <Card v-else-if="!builds.length">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="text-muted-foreground">No builds yet</p>
        </CardContent>
      </Card>

      <template v-else-if="selected">
        <p v-if="missingRequested" class="text-xs text-muted-foreground" data-build-missing>
          That build is no longer in history; showing the latest build instead.
        </p>

        <!-- Mobile / tablet build selector (< lg) -->
        <div class="flex lg:hidden">
          <Select :model-value="selected.task_id" @update:model-value="onSelect">
            <SelectTrigger id="build-select" class="w-full" data-build-select>
              <SelectValue placeholder="Select build" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem
                v-for="build in builds"
                :key="build.task_id"
                :value="build.task_id"
                :data-build-option="build.task_id"
              >
                {{ optionLabel(build) }}
              </SelectItem>
            </SelectContent>
          </Select>
        </div>

        <div class="flex flex-1 min-h-0 flex-col lg:flex-row gap-4">
          <!-- Desktop build history list (lg+) -->
          <Card
            class="hidden lg:flex lg:flex-col lg:w-80 xl:w-88 shrink-0 min-h-0 gap-0 py-0 overflow-hidden"
            data-build-list
          >
            <div class="border-b px-4 py-3 text-sm font-medium shrink-0">
              Builds ({{ builds.length }})
            </div>
            <div class="min-h-0 flex-1 overflow-y-auto divide-y divide-border">
              <button
                v-for="build in builds"
                :key="build.task_id"
                type="button"
                :data-build-item="build.task_id"
                :aria-current="build.task_id === selected.task_id ? 'true' : undefined"
                :class="[
                  'w-full text-left px-3 py-2.5 border-l-2 transition-colors space-y-1',
                  build.task_id === selected.task_id
                    ? 'border-primary bg-muted/70'
                    : 'border-transparent hover:bg-muted/40',
                ]"
                @click="onSelect(build.task_id)"
              >
                <div class="flex items-center gap-2 min-w-0">
                  <StateIndicator v-bind="indicator(build)" />
                  <span class="font-mono text-xs font-medium truncate">
                    {{ buildHeading(build) }}
                  </span>
                  <Badge
                    v-if="build.deployed_on.length"
                    variant="secondary"
                    class="ml-auto shrink-0 text-[10px] px-1.5 py-0"
                    data-deployed-badge
                  >
                    Deployed
                  </Badge>
                </div>
                <div
                  class="flex items-center justify-between gap-2 text-xs text-muted-foreground pl-5"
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
              </button>
            </div>
          </Card>

          <!-- Selected build details and logs -->
          <div class="flex flex-1 min-w-0 min-h-0 flex-col gap-4">
            <Card data-build-card>
              <CardHeader class="border-b">
                <CardTitle class="flex flex-wrap items-center gap-2">
                  <StateIndicator v-bind="indicator(selected)" show-label />
                  <span class="font-mono text-sm" data-commit>
                    <a
                      v-if="selected.commit_url"
                      :href="selected.commit_url"
                      target="_blank"
                      rel="noopener noreferrer"
                      :class="['inline-flex items-center gap-1', link]"
                    >
                      {{ buildHeading(selected) }}
                      <ExternalLink class="w-3.5 h-3.5 shrink-0" />
                    </a>
                    <span v-else>{{ buildHeading(selected) }}</span>
                  </span>
                  <Badge v-if="selected.deployed_on.length" variant="secondary" data-deployed-on>
                    Deployed on {{ selected.deployed_on.join(', ') }}
                  </Badge>
                </CardTitle>
                <CardAction v-if="cancellable(selected)">
                  <CancelBuildButton
                    :project="project"
                    :application="application"
                    :applicationLabel="state?.application.label ?? application"
                    :taskId="selected.task_id"
                    @cancelled="outcome => onCancelled(selected, outcome)"
                  />
                </CardAction>
              </CardHeader>
              <CardContent class="space-y-3">
                <dl class="grid grid-cols-2 sm:grid-cols-4 gap-x-6 gap-y-2 text-xs">
                  <div>
                    <dt class="text-muted-foreground">Worker</dt>
                    <dd class="mt-0.5">
                      <RouterLink :to="`/workers/${selected.worker}`" :class="link">
                        {{ selected.worker }}
                      </RouterLink>
                    </dd>
                  </div>
                  <div v-for="time in times(selected)" :key="time.label">
                    <dt class="text-muted-foreground">{{ time.label }}</dt>
                    <dd class="mt-0.5">{{ time.value }}</dd>
                  </div>
                  <div v-if="selected.digest" data-digest>
                    <dt class="text-muted-foreground">Digest</dt>
                    <dd class="mt-0.5 font-mono" :title="selected.digest">
                      {{ selected.digest.replace('sha256:', '').slice(0, 12) }}
                    </dd>
                  </div>
                  <div data-build-id>
                    <dt class="text-muted-foreground">Build ID</dt>
                    <dd class="mt-0.5 font-mono text-muted-foreground">{{ selected.task_id }}</dd>
                  </div>
                </dl>

                <p
                  v-if="selected.reason"
                  :class="[
                    'text-xs whitespace-normal break-words',
                    selected.status === 'failed' ? TONES.error.text : TONES.neutral.text,
                  ]"
                  data-reason
                >
                  {{ selected.reason }}
                </p>
                <p
                  v-if="selected.deploys.length"
                  class="text-xs text-muted-foreground whitespace-normal"
                  data-deploys
                >
                  Deploys waiting on {{ selected.deploys.map(deploy => deploy.worker).join(', ') }}
                </p>
              </CardContent>
            </Card>

            <TaskLogs
              :key="selected.task_id"
              :taskId="selected.task_id"
              compact
              class="min-h-0 flex-1"
            />
          </div>
        </div>
      </template>
    </div>
  </main>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { toast } from 'vue-sonner'
import { CircleStop } from 'lucide-vue-next'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Spinner } from '@/components/ui/spinner'
import {
  Table,
  TableBody,
  TableCell,
  TableEmpty,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { watchState } from '@/lib/updates'
import { formatDate } from '@/lib/utils'
import {
  cancelBuild,
  fetchBuilds,
  type Build,
  type BuildsResponse,
  type IndicatorState,
} from '@/services/api'
import { duration } from '@/pages/Tasks/times'
import BuildState from './BuildState.vue'
import { applicationName, applicationPath, shortSha } from './states'

const state = ref<BuildsResponse>({ registries: [], active: [], finished: [] })
const isLoading = ref(true)
const error = ref('')
// The running builds whose Cancel was asked, until they end.
const cancelling = ref(new Set<string>())
let stop: (() => void) | undefined

const link =
  'underline decoration-muted-foreground/50 underline-offset-4 hover:decoration-foreground'

const builds = computed(() => [...state.value.active, ...state.value.finished])
// A build queued or running can be cancelled, unless its Cancel was asked already.
const cancellable = (build: Build) =>
  (build.status === 'queued' || build.status === 'running') && !cancelling.value.has(build.task_id)

const confirmation = (build: Build) => ({
  triggerText: 'Cancel',
  confirmText: 'Cancel build',
  title: 'Cancel build',
  body: `The build of ${applicationName(build.application)} stops, and the containers waiting for it keep running what they run now.`,
  icon: CircleStop,
  triggerVariant: 'outline' as const,
  destructive: true,
})

// The ref asked for and the commit it resolved to, once the build started.
function commit(build: Build) {
  if (build.ref === null) return '—'
  const ref = build.ref || 'Default branch'
  return build.sha ? `${ref} · ${shortSha(build.sha)}` : ref
}

function registryIndicator(status: string | null): { state: IndicatorState; label: string } {
  if (status === null) return { state: 'idle', label: 'Not known yet' }
  return status === 'running'
    ? { state: 'ok', label: 'Running' }
    : { state: 'error', label: 'Not running' }
}

// What a build's times say: when it was queued while it waits, when it started, and how long it ran once it ended.
function times(build: Build) {
  const shown: { label: string; value: string }[] = []
  if (build.status === 'queued' && build.queued_at)
    shown.push({ label: 'Queued', value: formatDate(build.queued_at) })
  if (build.started_at) shown.push({ label: 'Started', value: formatDate(build.started_at) })
  if (build.started_at && build.finished_at)
    shown.push({ label: 'Ran', value: duration(build.started_at, build.finished_at) })
  return shown
}

function show(next: BuildsResponse) {
  state.value = next
  error.value = ''
  const running = new Set(next.active.map(build => build.task_id))
  cancelling.value = new Set([...cancelling.value].filter(id => running.has(id)))
}

async function cancel(build: Build) {
  const { outcome } = await cancelBuild(build.task_id)
  if (outcome === 'cancelling') {
    cancelling.value = new Set([...cancelling.value, build.task_id])
    toast.success('Cancelling build')
  } else {
    state.value = {
      ...state.value,
      active: state.value.active.filter(each => each.task_id !== build.task_id),
    }
    toast.success('Build cancelled')
  }
}

// The registries and builds, loaded from their route and then pushed by the manager each time one changes.
onMounted(async () => {
  const watch = watchState('builds', fetchBuilds, show)
  stop = watch.stop
  try {
    await watch.first
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to load builds'
  } finally {
    isLoading.value = false
  }
})
onUnmounted(() => stop?.())
</script>

<template>
  <main class="flex-1 px-2 sm:px-4 py-4 relative">
    <div class="max-w-7xl mx-auto">
      <div v-if="isLoading" class="absolute inset-0 z-50 flex items-center justify-center">
        <div class="flex flex-col items-center gap-4">
          <Spinner />
          <p class="text-sm text-muted-foreground">Loading builds...</p>
        </div>
      </div>

      <Card v-else-if="error">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="text-muted-foreground text-lg">Failed to load builds</p>
          <p class="text-sm text-muted-foreground">{{ error }}</p>
        </CardContent>
      </Card>

      <div v-else class="space-y-6">
        <Card>
          <CardHeader>
            <CardTitle>Registries ({{ state.registries.length }})</CardTitle>
            <CardDescription>
              The images built for Git applications, kept on each worker that runs builds.
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-6">
            <p
              v-if="!state.registries.length"
              class="py-4 text-center text-sm text-muted-foreground"
              data-no-registries
            >
              No worker runs builds. Turn builds on in a worker's settings.
            </p>
            <section
              v-for="registry in state.registries"
              :key="registry.worker"
              class="space-y-2"
              data-registry
            >
              <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
                <RouterLink :to="`/workers/${registry.worker}`" :class="['font-medium', link]">
                  {{ registry.worker }}
                </RouterLink>
                <span class="font-mono text-xs text-muted-foreground break-all">{{
                  registry.host
                }}</span>
                <StateIndicator v-bind="registryIndicator(registry.status)" show-label />
              </div>
              <p v-if="!registry.images.length" class="text-sm text-muted-foreground">No images</p>
              <Table v-else>
                <TableHeader class="bg-muted/50">
                  <TableRow>
                    <TableHead>Application</TableHead>
                    <TableHead>Commit</TableHead>
                    <TableHead>Digest</TableHead>
                    <TableHead>Built</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  <TableRow
                    v-for="image in registry.images"
                    :key="`${image.repository}:${image.tag}@${image.digest}`"
                    data-image
                  >
                    <TableCell class="text-xs">
                      <RouterLink
                        v-if="image.application"
                        :to="applicationPath(image.application)"
                        :class="link"
                      >
                        {{ applicationName(image.application) }}
                      </RouterLink>
                      <span v-else>{{ applicationName(null) }}</span>
                    </TableCell>
                    <TableCell
                      class="font-mono text-xs"
                      :title="`${image.repository}:${image.tag}`"
                    >
                      {{ shortSha(image.tag) }}
                    </TableCell>
                    <TableCell class="font-mono text-xs" :title="image.digest">
                      {{ image.digest.replace('sha256:', '').slice(0, 12) }}
                    </TableCell>
                    <TableCell class="text-xs whitespace-nowrap">{{
                      formatDate(image.built_at)
                    }}</TableCell>
                  </TableRow>
                </TableBody>
              </Table>
            </section>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Builds ({{ builds.length }})</CardTitle>
            <CardDescription>
              Each Deploy of a Git application builds its image first.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <!-- Desktop table (md+) -->
            <div class="hidden md:block">
              <Table>
                <TableHeader class="bg-muted/50">
                  <TableRow>
                    <TableHead>Build</TableHead>
                    <TableHead>Application</TableHead>
                    <TableHead>Worker</TableHead>
                    <TableHead>Commit</TableHead>
                    <TableHead>Times</TableHead>
                    <TableHead><span class="sr-only">Actions</span></TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  <TableEmpty v-if="!builds.length" :colspan="6">No builds</TableEmpty>
                  <TableRow
                    v-for="build in builds"
                    :key="build.task_id"
                    class="align-top"
                    :data-build="build.task_id"
                  >
                    <TableCell>
                      <BuildState :build="build" :cancelling="cancelling.has(build.task_id)" />
                    </TableCell>
                    <TableCell class="text-xs whitespace-normal">
                      <RouterLink
                        v-if="build.application"
                        :to="applicationPath(build.application)"
                        :class="link"
                      >
                        {{ applicationName(build.application) }}
                      </RouterLink>
                      <span v-else>{{ applicationName(null) }}</span>
                    </TableCell>
                    <TableCell class="text-xs">
                      <RouterLink :to="`/workers/${build.worker}`" :class="link">{{
                        build.worker
                      }}</RouterLink>
                    </TableCell>
                    <TableCell class="text-xs" data-commit>{{ commit(build) }}</TableCell>
                    <TableCell class="text-xs whitespace-nowrap">
                      <dl class="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-2">
                        <template v-for="time in times(build)" :key="time.label">
                          <dt class="text-muted-foreground">{{ time.label }}</dt>
                          <dd>{{ time.value }}</dd>
                        </template>
                      </dl>
                    </TableCell>
                    <TableCell class="text-right">
                      <ConfirmationButton
                        v-if="cancellable(build)"
                        v-bind="confirmation(build)"
                        :on-confirm="() => cancel(build)"
                      />
                    </TableCell>
                  </TableRow>
                </TableBody>
              </Table>
            </div>

            <!-- Mobile cards (< md) -->
            <div class="md:hidden space-y-2">
              <p v-if="!builds.length" class="py-4 text-center text-sm text-muted-foreground">
                No builds
              </p>
              <Card
                v-for="build in builds"
                :key="build.task_id"
                class="gap-0 py-0"
                :data-build-card="build.task_id"
              >
                <CardContent class="space-y-3 p-3">
                  <BuildState :build="build" :cancelling="cancelling.has(build.task_id)" />
                  <dl class="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
                    <dt class="text-muted-foreground">Application</dt>
                    <dd class="break-words">{{ applicationName(build.application) }}</dd>
                    <dt class="text-muted-foreground">Worker</dt>
                    <dd class="break-all">{{ build.worker }}</dd>
                    <dt class="text-muted-foreground">Commit</dt>
                    <dd>{{ commit(build) }}</dd>
                    <template v-for="time in times(build)" :key="time.label">
                      <dt class="text-muted-foreground">{{ time.label }}</dt>
                      <dd>{{ time.value }}</dd>
                    </template>
                  </dl>
                  <ConfirmationButton
                    v-if="cancellable(build)"
                    v-bind="confirmation(build)"
                    :on-confirm="() => cancel(build)"
                  />
                </CardContent>
              </Card>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  </main>
</template>

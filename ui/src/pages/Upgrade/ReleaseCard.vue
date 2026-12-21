<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { CircleArrowUp, CircleCheck, RefreshCw, TriangleAlert } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import ActionButton from '@/components/ActionButton.vue'
import { formatDate } from '@/lib/utils'
import { useWatchedState } from '@/composables/useWatchedState'
import { fetchRelease, refreshRelease, type Release } from '@/services/api'
import { useAppStore } from '@/stores/app'
import ReleaseNotes from './ReleaseNotes.vue'

const appStore = useAppStore()

const refreshing = ref(false)
const refreshError = ref('')

const {
  data: release,
  loading: notesLoading,
  error: notesError,
} = useWatchedState<Release>({
  topic: 'release',
  load: fetchRelease,
  errorMessage: 'Failed to load release notes',
  onState: finishRefresh,
})

const publishedDate = computed(() =>
  release.value?.published_at ? formatDate(release.value.published_at) : ''
)

const REFRESH_TIMEOUT_MS = 60_000
let fetchedBefore: string | null = null
let refreshTimer: ReturnType<typeof setTimeout> | undefined
let refreshGeneration = 0

// A refresh is over when a release fetched after the click is pushed.
function finishRefresh(next: Release) {
  if (refreshing.value && next.fetched_at && next.fetched_at !== fetchedBefore) {
    refreshGeneration++
    clearTimeout(refreshTimer)
    refreshTimer = undefined
    refreshing.value = false
  }
}

async function onRefresh() {
  if (refreshing.value || appStore.changesRefusal) return
  clearTimeout(refreshTimer)
  const current = ++refreshGeneration
  refreshing.value = true
  refreshError.value = ''
  fetchedBefore = release.value?.fetched_at ?? null
  refreshTimer = setTimeout(() => {
    if (current !== refreshGeneration || !refreshing.value) return
    refreshGeneration++
    refreshTimer = undefined
    refreshing.value = false
    refreshError.value = 'Refresh timed out. Please try again.'
  }, REFRESH_TIMEOUT_MS)
  try {
    await refreshRelease()
  } catch (err) {
    if (current !== refreshGeneration) return
    clearTimeout(refreshTimer)
    refreshTimer = undefined
    refreshing.value = false
    refreshError.value = err instanceof Error ? err.message : 'Failed to refresh release'
  }
}

onUnmounted(() => {
  refreshGeneration++
  clearTimeout(refreshTimer)
  refreshTimer = undefined
})
</script>

<template>
  <Card>
    <CardHeader>
      <CardTitle class="flex items-center gap-2">
        <component :is="appStore.updateAvailable ? CircleArrowUp : CircleCheck" class="h-4 w-4" />
        {{ appStore.updateAvailable ? 'Update available' : 'Sage is up to date' }}
      </CardTitle>
      <CardDescription>
        <template v-if="appStore.updateAvailable">
          v{{ appStore.info?.version }} → v{{ appStore.info?.latest_version }}
        </template>
        <template v-else>You're on the latest version (v{{ appStore.info?.version }}).</template>
      </CardDescription>
      <CardAction>
        <ActionButton
          variant="outline"
          :disabled="refreshing || !!appStore.changesRefusal"
          :reason="appStore.changesRefusal"
          @click="onRefresh"
        >
          <RefreshCw :class="['h-3.5 w-3.5', refreshing && 'animate-spin']" />
          Check for updates
        </ActionButton>
      </CardAction>
    </CardHeader>
    <CardContent class="space-y-4">
      <Alert v-if="refreshError" variant="destructive">
        <TriangleAlert />
        <AlertDescription>{{ refreshError }}</AlertDescription>
      </Alert>

      <div v-if="notesLoading" class="space-y-2">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-full" />
        <Skeleton class="h-4 w-5/6" />
      </div>
      <Alert v-else-if="notesError" variant="destructive">
        <TriangleAlert />
        <AlertTitle>Couldn't load release notes</AlertTitle>
        <AlertDescription>{{ notesError }}</AlertDescription>
      </Alert>
      <div v-else-if="release" class="space-y-1">
        <div class="flex items-baseline gap-2">
          <Button
            v-if="release.html_url"
            as="a"
            :href="release.html_url"
            target="_blank"
            rel="noreferrer"
            variant="link"
            class="h-auto p-0 text-base font-semibold"
          >
            {{ release.name || `v${release.version}` }}
          </Button>
          <span v-else class="text-base font-semibold">
            {{ release.name || `v${release.version}` }}
          </span>
          <span v-if="publishedDate" class="text-sm text-muted-foreground">
            {{ publishedDate }}
          </span>
        </div>
        <ReleaseNotes :body="release.body ?? ''" />
      </div>
    </CardContent>
  </Card>
</template>

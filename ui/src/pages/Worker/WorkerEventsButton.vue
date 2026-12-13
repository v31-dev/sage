<script setup lang="ts">
import { computed, ref, useAttrs } from 'vue'
import { Logs } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import LogDialog from '@/components/LogDialog.vue'
import TaskLogs from '@/components/TaskLogs.vue'
import {
  dedupeEventRuns,
  eventRunKey,
  formatEventReason,
  formatWorkerEventOption,
  formatWorkerEventSummary,
} from '@/lib/events'
import { formatDate } from '@/lib/utils'
import { fetchWorkerEvents, type WorkerEvent } from '@/services/api'

defineOptions({ inheritAttrs: false })

const props = defineProps<{ hostname: string }>()
const attrs = useAttrs()

const isOpen = ref(false)
const loading = ref(false)
const error = ref('')
const events = ref<WorkerEvent[]>([])
const selectedRun = ref('')
let loads = 0

const runs = computed(() => dedupeEventRuns(events.value))
const selectedEvent = computed(() =>
  runs.value.find(event => eventRunKey(event) === selectedRun.value)
)
const selectedReason = computed(() => formatEventReason(selectedEvent.value?.reason ?? null))

async function load() {
  const current = ++loads
  loading.value = true
  error.value = ''
  try {
    const fetched = await fetchWorkerEvents(props.hostname)
    if (current !== loads) return
    events.value = fetched
    const nextRuns = dedupeEventRuns(fetched)
    selectedRun.value = nextRuns[0] ? eventRunKey(nextRuns[0]) : ''
  } catch (err) {
    if (current !== loads) return
    error.value = err instanceof Error ? err.message : 'Failed to load event logs'
  } finally {
    if (current === loads) loading.value = false
  }
}
</script>

<template>
  <LogDialog
    :key="props.hostname"
    v-model:open="isOpen"
    :title="`Event Logs · ${props.hostname}`"
    :copy-id="selectedEvent?.task_id ?? null"
    copy-id-label="Task"
  >
    <template #trigger>
      <Button v-bind="attrs" variant="outline" size="sm" @click="load">
        <Logs />
        Event Logs
      </Button>
    </template>

    <template #info>
      <dl
        class="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1 sm:grid-cols-2 sm:gap-x-8"
      >
        <div
          class="contents sm:grid sm:grid-cols-[max-content_minmax(0,1fr)] sm:content-start sm:gap-x-4 sm:gap-y-1"
        >
          <dt class="text-muted-foreground">Worker</dt>
          <dd class="font-mono">{{ props.hostname }}</dd>
          <template v-if="selectedEvent">
            <dt class="text-muted-foreground">Event</dt>
            <dd data-event-summary>{{ formatWorkerEventSummary(selectedEvent) }}</dd>
          </template>
        </div>
        <div
          v-if="selectedEvent"
          class="contents sm:grid sm:grid-cols-[max-content_minmax(0,1fr)] sm:content-start sm:gap-x-4 sm:gap-y-1"
        >
          <dt class="text-muted-foreground">Recorded</dt>
          <dd>{{ formatDate(selectedEvent.created_at) }}</dd>
          <template v-if="selectedReason">
            <dt class="text-muted-foreground">Details</dt>
            <dd class="break-words font-mono" data-event-reason>{{ selectedReason }}</dd>
          </template>
        </div>
      </dl>
    </template>

    <template v-if="!loading && !error && runs.length > 0" #controls>
      <Select v-model="selectedRun">
        <SelectTrigger id="worker-event-select" class="w-full" aria-label="Select event">
          <SelectValue placeholder="Select event" />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="event in runs" :key="eventRunKey(event)" :value="eventRunKey(event)">
            {{ formatWorkerEventOption(event) }}
          </SelectItem>
        </SelectContent>
      </Select>
    </template>

    <div v-if="loading" class="flex justify-center py-8" data-loading>
      <Spinner class="animate-spin" />
    </div>
    <p v-else-if="error" class="text-sm text-destructive" data-error>{{ error }}</p>
    <p
      v-else-if="runs.length === 0"
      class="py-8 text-center text-sm text-muted-foreground"
      data-empty
    >
      No events recorded yet.
    </p>
    <TaskLogs
      v-else-if="selectedEvent?.task_id"
      :key="selectedEvent.task_id"
      :taskId="selectedEvent.task_id"
    />
    <p v-else class="py-8 text-center text-sm text-muted-foreground" data-no-logs>
      This event has no task logs.
    </p>
  </LogDialog>
</template>

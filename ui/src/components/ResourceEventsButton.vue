<script setup lang="ts" generic="T extends ResourceEvent">
import { computed, ref, useAttrs, watch } from 'vue'
import { Logs } from '@lucide/vue'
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
import NewMark from '@/components/NewMark.vue'
import TaskLogs from '@/components/TaskLogs.vue'
import { useFeedList } from '@/composables/useFeedList'
import { useNewRows } from '@/composables/useNewRows'
import { dedupeEventRuns, eventRunKey, type EventDetail, type ResourceEvent } from '@/lib/events'
import { eventIndicator } from '@/lib/indicators'
import { taskTimeline } from '@/lib/tasks'
import {
  fetchTaskHistory,
  matchesTaskHistoryQuery,
  type FinishedTask,
  type TaskRunTimes,
} from '@/services/api'

defineOptions({ inheritAttrs: false })

const props = defineProps<{
  title: string
  // The events' feed, followed while the dialog is open.
  topic: string
  // The scope of the tasks that record these events, whose finishes the dialog follows.
  scope: string
  // The newest events, or those after the event `afterId`.
  load: (afterId?: number) => Promise<T[]>
  formatOption: (event: T) => string
  details: (event: T) => EventDetail[]
}>()
const attrs = useAttrs()

// The newest finished tasks of the scope loaded when the socket connects, to catch finishes a reconnect missed.
const FINISHED_LOADED = 100

const isOpen = ref(false)
const selectedRun = ref('')

const {
  rows: events,
  loaded,
  loading,
  error,
} = useFeedList<T>({
  topic: computed(() => (isOpen.value ? props.topic : null)),
  // Newest first: the order they were recorded in.
  order: (a, b) => b.id - a.id,
  newestFirst: true,
  key: event => event.id,
  load: async (_, newest) => ({ rows: await props.load(newest?.id) }),
})
// The tasks of the scope that finished: an event holds its task's times as it was recorded, and the finish comes here.
const { rows: finished } = useFeedList<FinishedTask, { scope: string }>({
  topic: computed(() => (isOpen.value ? 'task-history' : null)),
  order: (a, b) => (a.finished_at < b.finished_at ? 1 : a.finished_at > b.finished_at ? -1 : 0),
  newestFirst: true,
  key: task => task.task_id,
  query: () => ({ scope: props.scope }),
  matches: matchesTaskHistoryQuery,
  load: async query => ({
    rows: (await fetchTaskHistory({ ...query, limit: FINISHED_LOADED })).tasks,
  }),
})

const runs = computed(() => dedupeEventRuns(events.value))
const selectedEvent = computed(() =>
  runs.value.find(event => eventRunKey(event) === selectedRun.value)
)
const selectedDetails = computed(() =>
  selectedEvent.value ? props.details(selectedEvent.value) : []
)
const finishedTasks = computed(() => new Map(finished.value.map(task => [task.task_id, task])))
const selectedTimes = computed((): TaskRunTimes | null => {
  const event = selectedEvent.value
  const done = event?.task_id ? finishedTasks.value.get(event.task_id) : undefined
  if (done)
    return {
      queued_at: done.created_at,
      started_at: done.started_at,
      finished_at: done.finished_at,
    }
  return event?.task ?? null
})

// The runs that came while the dialog was open, marked until chosen.
const { isNew, unnoticed, notice } = useNewRows(
  () => (loaded.value ? runs.value.map(eventRunKey) : null),
  () => selectedRun.value
)

// The run chosen stays chosen as events come; the newest is chosen on opening and when the chosen one is gone.
watch(isOpen, open => {
  if (open) selectedRun.value = ''
})
watch(runs, next => {
  const keys = next.map(eventRunKey)
  if (!keys.includes(selectedRun.value)) selectedRun.value = keys[0] ?? ''
})
</script>

<template>
  <LogDialog
    v-model:open="isOpen"
    :title="props.title"
    :run-id="selectedEvent?.task_id ?? null"
    :run-times="selectedTimes ? taskTimeline(selectedTimes) : ''"
    :indicator="selectedEvent ? eventIndicator(selectedEvent.transition) : undefined"
  >
    <template #trigger>
      <Button v-bind="attrs" variant="outline" size="sm">
        <Logs />
        Event Logs
      </Button>
    </template>

    <template v-if="!loading && !error && runs.length > 0" #controls>
      <Select v-model="selectedRun" @update:open="open => open && notice()">
        <SelectTrigger id="event-select" class="w-full" aria-label="Select event">
          <SelectValue placeholder="Select event" />
          <NewMark v-if="unnoticed" dot class="ml-auto" />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="event in runs" :key="eventRunKey(event)" :value="eventRunKey(event)">
            {{ props.formatOption(event) }}
            <template v-if="isNew(eventRunKey(event))" #trailing><NewMark /></template>
          </SelectItem>
        </SelectContent>
      </Select>
    </template>

    <template v-if="!loading && !error && selectedDetails.length > 0" #info>
      <dl class="flex flex-wrap gap-x-6 gap-y-1.5" data-event-reason>
        <div
          v-for="detail in selectedDetails"
          :key="detail.label"
          class="flex min-w-0 items-baseline gap-1.5"
        >
          <dt class="shrink-0 text-muted-foreground">{{ detail.label }}</dt>
          <dd class="min-w-0 font-medium whitespace-pre-line wrap-anywhere">{{ detail.value }}</dd>
        </div>
      </dl>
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

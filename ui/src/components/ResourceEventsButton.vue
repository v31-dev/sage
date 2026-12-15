<script setup lang="ts" generic="T extends ResourceEvent">
import { computed, ref, shallowRef, useAttrs } from 'vue'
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
import TaskLogs from '@/components/TaskLogs.vue'
import { dedupeEventRuns, eventRunKey, type EventDetail, type ResourceEvent } from '@/lib/events'
import { eventIndicator } from '@/lib/indicators'
import { taskTimeline } from '@/lib/tasks'

defineOptions({ inheritAttrs: false })

const props = defineProps<{
  title: string
  load: () => Promise<T[]>
  formatOption: (event: T) => string
  details: (event: T) => EventDetail[]
}>()
const attrs = useAttrs()

const isOpen = ref(false)
const loading = ref(false)
const error = ref('')
const events = shallowRef<T[]>([])
const selectedRun = ref('')
// Only the newest load's answer is shown.
let loads = 0

const runs = computed(() => dedupeEventRuns(events.value))
const selectedEvent = computed(() =>
  runs.value.find(event => eventRunKey(event) === selectedRun.value)
)
const selectedDetails = computed(() =>
  selectedEvent.value ? props.details(selectedEvent.value) : []
)

async function loadEvents() {
  const current = ++loads
  loading.value = true
  error.value = ''
  try {
    const fetched = await props.load()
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
    v-model:open="isOpen"
    :title="props.title"
    :run-id="selectedEvent?.task_id ?? null"
    :run-times="selectedEvent?.task ? taskTimeline(selectedEvent.task) : ''"
    :indicator="selectedEvent ? eventIndicator(selectedEvent.transition) : undefined"
  >
    <template #trigger>
      <Button v-bind="attrs" variant="outline" size="sm" @click="loadEvents">
        <Logs />
        Event Logs
      </Button>
    </template>

    <template v-if="!loading && !error && runs.length > 0" #controls>
      <Select v-model="selectedRun">
        <SelectTrigger id="event-select" class="w-full" aria-label="Select event">
          <SelectValue placeholder="Select event" />
        </SelectTrigger>
        <SelectContent>
          <SelectItem v-for="event in runs" :key="eventRunKey(event)" :value="eventRunKey(event)">
            {{ props.formatOption(event) }}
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

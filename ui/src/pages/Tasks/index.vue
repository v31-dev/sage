<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { toast } from 'vue-sonner'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import FieldHelp from '@/components/FieldHelp.vue'
import FilterBar, { type FilterDropdown, type FilterField } from '@/components/FilterBar.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import TaskCard from './TaskCard.vue'
import TaskTable from './TaskTable.vue'
import { useDesktop } from '@/composables/useDesktop'
import { useFeedList } from '@/composables/useFeedList'
import { useWatchedState } from '@/composables/useWatchedState'
import { localTimeToUTC, parseDate, toLocalTime } from '@/lib/utils'
import {
  fetchTaskHistory,
  fetchTaskHistoryFilters,
  fetchTasks,
  matchesTaskHistoryQuery,
  type FinishedTask,
  type QueueResponse,
  type TaskHistoryFilters,
  type TaskHistoryQuery,
} from '@/services/api'

// The finished tasks: the newest load at first, and the list grows as tasks finish, up to the ceiling.
const FIRST = 100
const CEILING = 1000

const {
  data: queueData,
  loading: queueLoading,
  error: queueError,
} = useWatchedState<QueueResponse>({
  topic: 'tasks',
  load: fetchTasks,
  errorMessage: 'Failed to load tasks',
})
const desktop = useDesktop()
const queue = computed(() => queueData.value ?? { running: [], queued: [] })
const choices = ref<TaskHistoryFilters>({ names: [], executors: [], statuses: [] })
const route = useRoute()

function linked(key: string) {
  const value = route.query[key]
  return typeof value === 'string' ? value : ''
}

function linkedTime(key: string) {
  const time = parseDate(linked(key))
  return Number.isNaN(time.getTime()) ? '' : toLocalTime(time)
}

// From and To are local times, as their fields hold them. A notice's link sets the first filters, its times in UTC.
const filters = ref({
  name: '',
  executor: '',
  status: linked('status'),
  scope: '',
  label: '',
  from: linkedTime('from'),
  to: linkedTime('to'),
})

// A quiet task shows only once it fails, in the finished list.
const queueSections = computed(() => [
  {
    title: 'Running',
    section: 'running' as const,
    rows: queue.value.running.filter(task => !task.quiet),
  },
  {
    title: 'Queued',
    section: 'queued' as const,
    rows: queue.value.queued.filter(task => !task.quiet),
  },
])

const dropdowns = computed<FilterDropdown[]>(() => [
  { key: 'status', label: 'Status', any: 'Any status', options: choices.value.statuses },
  { key: 'name', label: 'Name', any: 'Any name', options: choices.value.names },
  { key: 'executor', label: 'Executor', any: 'Any executor', options: choices.value.executors },
])

const fields: FilterField[] = [
  { key: 'scope', label: 'Scope', type: 'text', placeholder: 'e.g. worker:w1 or worker:w*' },
  { key: 'label', label: 'Label', type: 'text', placeholder: 'e.g. shop / web' },
  { key: 'from', label: 'From', type: 'datetime-local' },
  { key: 'to', label: 'To', type: 'datetime-local' },
]

const query = computed<TaskHistoryQuery>(() => {
  const { name, executor, status, scope, label, from, to } = filters.value
  return {
    name,
    executor,
    status,
    scope,
    label,
    from_ts: localTimeToUTC(from),
    to_ts: localTimeToUTC(to),
  }
})

function newestFinishedFirst(a: FinishedTask, b: FinishedTask) {
  if (a.finished_at !== b.finished_at) return a.finished_at < b.finished_at ? 1 : -1
  return a.task_id === b.task_id ? 0 : a.task_id < b.task_id ? 1 : -1
}

const {
  rows: finished,
  total,
  loading: finishedLoading,
  error: finishedError,
} = useFeedList<FinishedTask, TaskHistoryQuery>({
  topic: 'task-history',
  order: newestFinishedFirst,
  newestFirst: true,
  key: task => task.task_id,
  query: () => query.value,
  matches: matchesTaskHistoryQuery,
  ceiling: CEILING,
  // The newest that match, also each time the socket connects: what the list holds is merged with them.
  load: async filters => {
    const page = await fetchTaskHistory({ ...filters, limit: FIRST })
    return { rows: page.tasks, total: page.total }
  },
})

// Until the queue and the finished tasks have each loaded, or failed to, the first time; a load for new filters keeps
// the page.
const finishedLoaded = ref(false)
watch(finishedLoading, loading => (finishedLoaded.value ||= !loading))
const isLoading = computed(() => queueLoading.value || !finishedLoaded.value)

onMounted(() => {
  fetchTaskHistoryFilters()
    .then(next => (choices.value = next))
    .catch(() => toast.error('Failed to load tasks'))
})
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading tasks..." />

    <div v-else class="space-y-6">
      <!-- Running and queued tasks (in-memory) -->
      <p v-if="queueError" class="text-sm text-destructive" data-queue-error>{{ queueError }}</p>
      <Card v-for="section in queueSections" v-else :key="section.title">
        <CardHeader>
          <CardTitle>{{ section.title }} ({{ section.rows.length }})</CardTitle>
        </CardHeader>
        <CardContent>
          <p v-if="!section.rows.length" class="text-sm text-muted-foreground" data-queue-empty>
            No {{ section.section }} tasks
          </p>
          <TaskTable v-else-if="desktop" :rows="section.rows" :section="section.section" />
          <div v-else class="space-y-2">
            <TaskCard
              v-for="t in section.rows"
              :key="t.task_id"
              :task="t"
              :section="section.section"
            />
          </div>
        </CardContent>
      </Card>

      <!-- Completed, failed and cancelled tasks (from the DB) -->
      <Card>
        <CardHeader>
          <CardTitle>Finished ({{ total ?? 0 }})</CardTitle>
        </CardHeader>
        <CardContent class="space-y-4">
          <FilterBar id="task" v-model="filters" :dropdowns="dropdowns" :fields="fields" />

          <p v-if="finishedError" class="text-sm text-destructive" data-finished-error>
            {{ finishedError }}
          </p>

          <p
            v-if="total !== null && total > finished.length"
            class="flex items-center gap-1 text-xs text-muted-foreground"
          >
            Showing the latest {{ finished.length }} of {{ total }}.
            <FieldHelp
              :text="`The latest ${FIRST} load at first, and the list grows as tasks finish, up to ${CEILING}. Narrow the filters to see older ones.`"
            />
          </p>

          <template v-if="!finishedError">
            <TaskTable v-if="desktop" :rows="finished" section="finished" />
            <div v-else class="space-y-2">
              <p v-if="!finished.length" class="py-4 text-center text-sm text-muted-foreground">
                No finished tasks
              </p>
              <TaskCard v-for="t in finished" :key="t.task_id" :task="t" section="finished" />
            </div>
          </template>
        </CardContent>
      </Card>
    </div>
  </PageShell>
</template>

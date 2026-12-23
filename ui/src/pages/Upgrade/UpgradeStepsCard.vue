<script setup lang="ts">
import { computed, ref } from 'vue'
import { CircleCheck, TriangleAlert } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Card, CardAction, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Spinner } from '@/components/ui/spinner'
import ActionButton from '@/components/ActionButton.vue'
import { useWatchedState } from '@/composables/useWatchedState'
import { taskSummary } from '@/lib/tasks'
import { TONES } from '@/lib/tone'
import { plural } from '@/lib/utils'
import { fetchTasks, type QueueResponse } from '@/services/api'
import { useAppStore } from '@/stores/app'
import MigrationLogsButton from './MigrationLogsButton.vue'

// `migrationRun`, from a notification's link, opens the Migration Logs on that run at once.
const props = defineProps<{ migrationRun?: string }>()

const appStore = useAppStore()

const toggling = ref(false)
const pauseError = ref('')
// `tasksError`: the first load of the tasks failed, until a push brings them.
const { data: queue, error: tasksError } = useWatchedState<QueueResponse>({
  topic: 'tasks',
  load: fetchTasks,
  errorMessage: 'Failed to load tasks',
})

const state = computed(() => appStore.info?.state ?? 'running')
const running = computed(() => queue.value?.running ?? [])
// What a restart does with the waiting tasks: a container's Deploy, Stop or Delete is asked again, and so is a Git
// application's build, for the Deploys that wait for it.
const ASKED_AGAIN = ['build', 'deploy', 'stop', 'delete', 'force_delete']
const queuedAgain = computed(
  () => queue.value?.queued.filter(task => ASKED_AGAIN.includes(task.name)).length ?? 0
)
const queuedDropped = computed(() => (queue.value?.queued.length ?? 0) - queuedAgain.value)
const safeToStop = computed(
  () => state.value === 'paused' && queue.value !== null && running.value.length === 0
)

async function onToggle() {
  toggling.value = true
  pauseError.value = ''
  try {
    await (state.value === 'paused' ? appStore.resume() : appStore.pause())
  } catch (err) {
    pauseError.value = err instanceof Error ? err.message : 'Failed to change state'
  } finally {
    toggling.value = false
  }
}
</script>

<template>
  <Card>
    <CardHeader>
      <CardTitle>How to upgrade</CardTitle>
      <CardAction class="flex flex-wrap justify-end gap-2">
        <MigrationLogsButton :run="props.migrationRun" />
        <ActionButton
          :variant="state === 'paused' ? 'default' : 'outline'"
          :disabled="toggling || state === 'stopping'"
          :reason="state === 'stopping' ? 'Sage is stopping.' : undefined"
          @click="onToggle"
        >
          <Spinner v-if="toggling" class="animate-spin" />
          {{ state === 'paused' ? 'Resume' : 'Pause' }}
        </ActionButton>
      </CardAction>
    </CardHeader>
    <CardContent class="space-y-3">
      <Alert v-if="pauseError" variant="destructive">
        <TriangleAlert />
        <AlertDescription>{{ pauseError }}</AlertDescription>
      </Alert>
      <ol class="list-decimal space-y-1 pl-5 text-sm">
        <li>
          Back up on the <RouterLink to="/backups" class="underline">Backups</RouterLink> page and
          wait until the backup is listed.
        </li>
        <li class="space-y-1">
          <p>Pause Sage and wait until it's safe to stop.</p>
          <p v-if="state === 'stopping'" class="text-muted-foreground">Sage is stopping.</p>
          <template v-else-if="state === 'paused'">
            <p v-if="safeToStop" class="flex items-center gap-2 font-medium">
              <CircleCheck :class="['h-4 w-4', TONES.success.text]" />
              Safe to stop.
              <span
                v-if="queuedAgain || queuedDropped"
                class="font-normal text-muted-foreground"
                data-waiting
              >
                <template v-if="queuedAgain">
                  {{ plural(queuedAgain, 'waiting action') }} will continue after the restart.
                </template>
                <template v-if="queuedDropped">
                  {{ plural(queuedDropped, 'waiting action') }} will be dropped.
                </template>
              </span>
            </p>
            <p v-else-if="!queue && tasksError" class="text-destructive" data-tasks-error>
              Couldn't check what is running: {{ tasksError }}
            </p>
            <p v-else-if="!queue" class="text-muted-foreground">Checking what is running…</p>
            <div v-else class="space-y-1">
              <p class="flex items-center gap-2">
                <Spinner class="animate-spin" />
                Waiting for {{ plural(running.length, 'running action') }} to finish:
              </p>
              <ul class="list-disc pl-5 text-muted-foreground" data-running>
                <li v-for="task in running" :key="task.task_id">{{ taskSummary(task) }}</li>
              </ul>
            </div>
          </template>
        </li>
        <li>
          Stop the container, set its image to
          <code>ghcr.io/v31-dev/sage:{{ appStore.info?.latest_version || '&lt;version&gt;' }}</code>
          and start it again; it starts unpaused.
        </li>
      </ol>
      <p class="text-sm text-muted-foreground">
        Stopping without pausing also works if the container's stop grace period gives running
        actions time to finish.
      </p>
    </CardContent>
  </Card>
</template>

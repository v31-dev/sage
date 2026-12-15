<script setup lang="ts">
import { computed } from 'vue'
import { Card, CardContent } from '@/components/ui/card'
import StateIndicator from '@/components/StateIndicator.vue'
import { Label } from '@/components/ui/label'
import KeyValueLines from './KeyValueLines.vue'
import TaskLogsButton from './TaskLogsButton.vue'
import TaskTimes from './TaskTimes.vue'
import { type TaskSection } from './times'
import { taskIndicator } from '@/lib/indicators'
import { type QueueTask, type FinishedTask } from '@/services/api'

const props = defineProps<{
  task: QueueTask | FinishedTask
  section: TaskSection
}>()

const hasLabels = computed(() => Object.keys(props.task.labels).length > 0)
</script>

<template>
  <Card class="gap-0 py-0">
    <CardContent class="space-y-3 p-3">
      <div class="space-y-1">
        <Label class="text-muted-foreground text-xs">Task ID</Label>
        <div class="flex items-center justify-between gap-2">
          <TaskLogsButton :task="props.task" />
          <StateIndicator
            v-if="props.section === 'finished'"
            v-bind="taskIndicator(props.task.status)"
            show-label
          />
        </div>
      </div>

      <div class="grid grid-cols-2 gap-3">
        <div class="space-y-1">
          <Label class="text-muted-foreground text-xs">Name</Label>
          <p class="font-mono text-sm break-all">{{ props.task.name }}</p>
        </div>
        <div class="space-y-1">
          <Label class="text-muted-foreground text-xs">Executor</Label>
          <p class="text-sm">{{ props.task.executor }}</p>
        </div>

        <div class="col-span-2 space-y-1">
          <Label class="text-muted-foreground text-xs">Scopes</Label>
          <p v-for="scope in props.task.scopes" :key="scope" class="font-mono text-xs break-all">
            {{ scope }}
          </p>
        </div>
        <div v-if="hasLabels" class="col-span-2 space-y-1" data-labels>
          <Label class="text-muted-foreground text-xs">Labels</Label>
          <KeyValueLines :entries="props.task.labels" class="text-sm break-words" />
        </div>
        <div class="col-span-2 space-y-1">
          <Label class="text-muted-foreground text-xs">Times</Label>
          <TaskTimes :task="props.task" :section="props.section" class="text-sm" />
        </div>
      </div>
    </CardContent>
  </Card>
</template>

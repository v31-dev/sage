<script setup lang="ts">
import { computed, ref } from 'vue'
import { ScrollText } from 'lucide-vue-next'
import LogDialog from '@/components/LogDialog.vue'
import TaskLogs from '@/components/TaskLogs.vue'
import { taskIndicator } from '@/lib/indicators'
import { LINK_CLASS } from '@/lib/tone'
import { type FinishedTask, type QueueTask } from '@/services/api'
import KeyValueLines from './KeyValueLines.vue'
import { taskTimes, type TaskSection } from './times'

const props = defineProps<{ task: QueueTask | FinishedTask; section: TaskSection }>()
const isOpen = ref(false)

const labelEntries = computed(() => Object.entries(props.task.labels))
</script>

<template>
  <LogDialog
    v-model:open="isOpen"
    :title="props.task.name"
    :copy-id="props.task.task_id"
    :indicator="taskIndicator(props.task.status)"
    mono-title
  >
    <template #trigger>
      <button
        :title="`View logs for task ${props.task.task_id}`"
        :class="['inline-flex items-center gap-0.5 font-mono text-xs cursor-pointer', LINK_CLASS]"
      >
        <ScrollText class="w-3 h-3 shrink-0" />
        {{ props.task.task_id }}
      </button>
    </template>

    <template #info>
      <div
        class="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1 sm:grid-cols-2 sm:gap-x-8"
      >
        <dl
          class="contents sm:grid sm:grid-cols-[max-content_minmax(0,1fr)] sm:content-start sm:gap-x-4 sm:gap-y-1"
        >
          <dt class="text-muted-foreground">Executor</dt>
          <dd data-executor>{{ props.task.executor }}</dd>
          <template v-for="time in taskTimes(props.task, props.section)" :key="time.label">
            <dt class="text-muted-foreground">{{ time.label }}</dt>
            <dd data-time>{{ time.value }}</dd>
          </template>
          <template v-if="labelEntries.length">
            <dt class="text-muted-foreground">Subjects</dt>
            <dd class="space-y-0.5" data-subjects>
              <div v-for="[name, value] in labelEntries" :key="name">
                <span class="text-muted-foreground">{{ name }}:</span> {{ value }}
              </div>
            </dd>
          </template>
        </dl>
        <dl
          v-if="props.task.scopes.length || Object.keys(props.task.params).length"
          class="contents sm:grid sm:grid-cols-[max-content_minmax(0,1fr)] sm:content-start sm:gap-x-4 sm:gap-y-1"
        >
          <template v-if="props.task.scopes.length">
            <dt class="text-muted-foreground">Scopes</dt>
            <dd class="font-mono break-all" data-scopes>
              <div v-for="scope in props.task.scopes" :key="scope">{{ scope }}</div>
            </dd>
          </template>
          <template v-if="Object.keys(props.task.params).length">
            <dt class="text-muted-foreground">Params</dt>
            <dd class="font-mono break-all" data-params>
              <KeyValueLines :entries="props.task.params" />
            </dd>
          </template>
        </dl>
      </div>
    </template>

    <TaskLogs v-if="isOpen" :taskId="props.task.task_id" />
  </LogDialog>
</template>

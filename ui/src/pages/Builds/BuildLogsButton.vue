<script setup lang="ts">
import { ref } from 'vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { ScrollText } from 'lucide-vue-next'
import StateIndicator from '@/components/StateIndicator.vue'
import TaskLogs from '@/components/TaskLogs.vue'
import { type Build } from '@/services/api'
import { BUILD_STATES, applicationName, shortSha } from './states'

// A build's log, as a task's log dialog shows it, by the build's id.
const props = defineProps<{ build: Build; cancelling?: boolean }>()
const isOpen = ref(false)
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <button
        :title="`View logs for build ${props.build.task_id}`"
        class="inline-flex items-center gap-0.5 font-mono text-xs text-violet-600 dark:text-violet-400 hover:underline underline-offset-2 cursor-pointer"
      >
        <ScrollText class="w-3 h-3 shrink-0" />
        {{ props.build.task_id }}
      </button>
    </DialogTrigger>
    <DialogContent class="flex flex-col sm:max-w-6xl">
      <DialogHeader>
        <div class="flex flex-wrap items-center justify-center gap-2 sm:justify-start sm:pr-8">
          <DialogTitle>Build of {{ applicationName(props.build.application) }}</DialogTitle>
          <StateIndicator
            v-bind="BUILD_STATES[props.cancelling ? 'cancelling' : props.build.status]"
            show-label
          />
        </div>
        <DialogDescription class="text-xs">
          <span class="font-mono">{{ props.build.task_id }}</span>
          · Worker: <span class="text-foreground">{{ props.build.worker }}</span>
          <template v-if="props.build.sha">
            · Commit: <span class="font-mono text-foreground">{{ shortSha(props.build.sha) }}</span>
          </template>
        </DialogDescription>
      </DialogHeader>
      <div class="flex min-h-0 flex-1 flex-col">
        <TaskLogs v-if="isOpen" :taskId="props.build.task_id" />
      </div>
    </DialogContent>
  </Dialog>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  Table,
  TableBody,
  TableCell,
  TableEmpty,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import StateIndicator from '@/components/StateIndicator.vue'
import KeyValueLines from './KeyValueLines.vue'
import TaskLogsButton from './TaskLogsButton.vue'
import TaskTimes from './TaskTimes.vue'
import { type TaskSection } from './times'
import { taskIndicator } from '@/lib/indicators'
import { type QueueTask, type FinishedTask } from '@/services/api'

const props = defineProps<{
  rows: (QueueTask | FinishedTask)[]
  section: TaskSection
}>()

const finished = computed(() => props.section === 'finished')
</script>

<template>
  <Table>
    <TableHeader class="bg-muted/50">
      <TableRow>
        <TableHead>Task</TableHead>
        <TableHead>Name</TableHead>
        <TableHead>Executor</TableHead>
        <TableHead>Scopes</TableHead>
        <TableHead>Labels</TableHead>
        <TableHead>Times</TableHead>
      </TableRow>
    </TableHeader>
    <TableBody>
      <TableEmpty v-if="!props.rows.length" :colspan="6">No {{ props.section }} tasks</TableEmpty>
      <TableRow v-for="t in props.rows" :key="t.task_id" class="align-top">
        <TableCell>
          <div class="flex items-center gap-1.5">
            <StateIndicator v-if="finished" v-bind="taskIndicator(t.status)" />
            <TaskLogsButton :task="t" />
          </div>
        </TableCell>
        <TableCell class="font-mono text-xs">{{ t.name }}</TableCell>
        <TableCell class="text-xs">{{ t.executor }}</TableCell>
        <TableCell class="max-w-[12rem] font-mono text-xs break-all whitespace-normal" data-scopes>
          <div v-for="scope in t.scopes" :key="scope">{{ scope }}</div>
        </TableCell>
        <TableCell class="max-w-xs text-xs whitespace-normal break-words" data-labels>
          <KeyValueLines :entries="t.labels" />
        </TableCell>
        <TableCell class="text-xs whitespace-nowrap">
          <TaskTimes :task="t" :section="props.section" />
        </TableCell>
      </TableRow>
    </TableBody>
  </Table>
</template>

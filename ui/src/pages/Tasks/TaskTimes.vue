<script setup lang="ts">
import { computed } from 'vue'
import { rowTimes, type TaskSection } from './times'
import { type QueueTask, type FinishedTask } from '@/services/api'

const props = defineProps<{
  task: QueueTask | FinishedTask
  section: TaskSection
}>()

const times = computed(() => rowTimes(props.task, props.section))
</script>

<template>
  <dl class="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-2" data-times>
    <template v-for="time in times.dates" :key="time.label">
      <dt class="text-muted-foreground">{{ time.label }}</dt>
      <dd>{{ time.value }}</dd>
    </template>
    <dd v-if="times.durations.length" class="col-span-2" data-durations>
      <span v-for="(time, index) in times.durations" :key="time.label">
        {{ index ? ' · ' : '' }}<span class="text-muted-foreground">{{ time.label }}</span>
        {{ time.value }}
      </span>
    </dd>
  </dl>
</template>

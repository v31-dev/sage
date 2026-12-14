<script setup lang="ts">
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import StateIndicator from '@/components/StateIndicator.vue'
import type { Indicator } from '@/services/api'

const props = withDefaults(
  defineProps<{
    title: string
    indicator?: Indicator
    monoTitle?: boolean
    // The subtitle: the run shown (a task's or a migration's) and its times.
    runId?: string | null
    runLabel?: string
    runTimes?: string
  }>(),
  { runLabel: 'Task' }
)

const open = defineModel<boolean>('open', { default: false })
</script>

<template>
  <Dialog v-model:open="open">
    <DialogTrigger asChild>
      <slot name="trigger" />
    </DialogTrigger>
    <DialogContent class="flex flex-col sm:max-w-6xl">
      <DialogHeader>
        <div class="flex flex-wrap items-center gap-2 pr-8">
          <DialogTitle :class="props.monoTitle ? 'font-mono' : undefined">
            {{ props.title }}
          </DialogTitle>
          <StateIndicator v-if="props.indicator" v-bind="props.indicator" show-label />
        </div>
        <DialogDescription v-if="props.runId || props.runTimes" class="text-xs" data-log-dialog-run>
          <template v-if="props.runId">
            {{ props.runLabel }} <span class="font-mono" data-log-dialog-id>{{ props.runId }}</span>
          </template>
          <template v-if="props.runId && props.runTimes"> · </template>
          {{ props.runTimes }}
        </DialogDescription>
        <DialogDescription v-else class="sr-only">
          {{ props.title }}
        </DialogDescription>
      </DialogHeader>

      <div v-if="$slots.controls || $slots.info" class="space-y-2">
        <div v-if="$slots.controls" class="space-y-2" data-log-dialog-controls>
          <slot name="controls" />
        </div>
        <div
          v-if="$slots.info"
          class="rounded-lg border bg-card px-3 py-2 text-xs"
          data-log-dialog-info
        >
          <slot name="info" />
        </div>
      </div>

      <div class="flex min-h-0 flex-1 flex-col" data-log-dialog-body>
        <slot />
      </div>
    </DialogContent>
  </Dialog>
</template>

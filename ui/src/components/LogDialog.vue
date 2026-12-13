<script setup lang="ts">
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import CopyButton from '@/components/CopyButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import type { Indicator } from '@/services/api'

const props = defineProps<{
  title: string
  // Optional monospace ID shown beside the title with one-click Copy (e.g. task_id or run_id).
  copyId?: string | null
  copyIdLabel?: string
  indicator?: Indicator
  description?: string
  monoTitle?: boolean
}>()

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
          <span
            v-if="props.copyId"
            class="inline-flex items-center gap-0.5 rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-muted-foreground"
            data-log-dialog-id
          >
            <span v-if="props.copyIdLabel" class="font-sans">{{ props.copyIdLabel }}:</span>
            <span>{{ props.copyId }}</span>
            <CopyButton :text="props.copyId" compact />
          </span>
        </div>
        <DialogDescription v-if="props.description" class="text-xs" data-log-dialog-description>
          {{ props.description }}
        </DialogDescription>
        <DialogDescription v-else class="sr-only">
          {{ props.title }}
        </DialogDescription>
      </DialogHeader>

      <div
        v-if="$slots.info"
        class="rounded-lg border bg-card p-3 text-xs sm:p-4"
        data-log-dialog-info
      >
        <slot name="info" />
      </div>

      <div v-if="$slots.controls" class="space-y-2" data-log-dialog-controls>
        <slot name="controls" />
      </div>

      <div class="flex min-h-0 flex-1 flex-col" data-log-dialog-body>
        <slot />
      </div>
    </DialogContent>
  </Dialog>
</template>

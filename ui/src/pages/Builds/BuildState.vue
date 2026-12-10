<script setup lang="ts">
import StateIndicator from '@/components/StateIndicator.vue'
import { TONES } from '@/lib/tone'
import { type Build } from '@/services/api'
import BuildLogsButton from './BuildLogsButton.vue'
import { BUILD_STATES } from './states'

// A build's state with its log, why it ended as it did, and the Deploys waiting on it.
const props = defineProps<{ build: Build; cancelling: boolean }>()
</script>

<template>
  <div class="space-y-1">
    <div class="flex flex-wrap items-center gap-1.5">
      <StateIndicator
        v-bind="BUILD_STATES[props.cancelling ? 'cancelling' : props.build.status]"
        show-label
      />
      <BuildLogsButton :build="props.build" :cancelling="props.cancelling" />
    </div>
    <p
      v-if="props.build.reason"
      :class="[
        'max-w-sm text-xs whitespace-normal break-words',
        props.build.status === 'failed' ? TONES.error.text : TONES.neutral.text,
      ]"
      data-reason
    >
      {{ props.build.reason }}
    </p>
    <p
      v-if="props.build.deploys.length"
      class="text-xs text-muted-foreground whitespace-normal"
      data-deploys
    >
      Deploys waiting on {{ props.build.deploys.map(deploy => deploy.worker).join(', ') }}
    </p>
  </div>
</template>

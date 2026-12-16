<script setup lang="ts">
import { TONES } from '@/lib/tone'
import { cn } from '@/lib/utils'

// The mark of a row that arrived while its view was open (`useNewRows`); `dot` is its sign on a dropdown's trigger.
const props = defineProps<{ dot?: boolean }>()
</script>

<template>
  <span
    v-if="props.dot"
    :class="cn('size-2 shrink-0 rounded-full', TONES.info.dot)"
    role="status"
    aria-label="New"
    data-new-dot
  />
  <span
    v-else
    :class="
      cn(
        'shrink-0 rounded-full border px-1.5 py-0 text-[10px] font-medium leading-4',
        TONES.info.chip
      )
    "
    data-new-mark
  >
    New
  </span>
</template>

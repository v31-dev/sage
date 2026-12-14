<script setup lang="ts">
import { computed } from 'vue'
import FieldHelp from '@/components/FieldHelp.vue'

// A heading with an optional info tip. The default slot is for the state shown beside it.
interface Props {
  title?: string
  tooltip?: string
  size?: 1 | 2 | 3 | 4 | 5 | 6
}

const props = withDefaults(defineProps<Props>(), {
  title: '',
  tooltip: '',
  size: 6,
})

const headingSize = computed(() => {
  const sizes: Record<number, string> = {
    1: 'text-4xl',
    2: 'text-3xl',
    3: 'text-2xl',
    4: 'text-xl',
    5: 'text-lg',
    6: 'text-base',
  }
  return sizes[props.size]
})
</script>

<template>
  <div class="flex w-fit items-center" :class="headingSize">
    <div v-if="props.title" class="font-semibold inline-flex items-center">
      {{ props.title }}
    </div>
    <!-- A badge is centred on the lowercase body of the title, which sits below its cap-height centre; an icon or dot stays on the middle of the line. -->
    <div
      v-if="$slots.default"
      class="ml-2 flex items-center has-data-[slot=badge]:translate-y-[0.09em]"
    >
      <slot />
    </div>
    <span v-if="props.tooltip" class="ml-1.5 inline-flex">
      <FieldHelp :text="props.tooltip" />
    </span>
  </div>
</template>

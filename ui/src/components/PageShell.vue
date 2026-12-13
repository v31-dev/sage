<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    width?: 'default' | 'narrow'
    fullHeight?: boolean
  }>(),
  {
    width: 'default',
    fullHeight: false,
  }
)

const widthClass = computed(() => (props.width === 'narrow' ? 'max-w-3xl' : 'max-w-7xl'))
</script>

<template>
  <main
    :class="
      props.fullHeight
        ? 'relative flex flex-1 flex-col overflow-hidden px-4 py-4'
        : 'relative flex-1 px-4 py-6'
    "
  >
    <div
      :class="[
        'mx-auto w-full',
        widthClass,
        props.fullHeight ? 'flex min-h-0 flex-1 flex-col gap-4' : 'space-y-6',
      ]"
    >
      <slot />
    </div>
  </main>
</template>

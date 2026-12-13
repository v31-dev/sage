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
        ? 'relative flex flex-1 flex-col overflow-hidden'
        : 'relative flex flex-1 flex-col'
    "
  >
    <div
      :class="[
        'mx-auto flex w-full flex-1 flex-col',
        widthClass,
        props.fullHeight ? 'min-h-0 gap-4 px-4 py-4' : 'gap-6 px-4 py-6',
      ]"
    >
      <slot />
    </div>
  </main>
</template>

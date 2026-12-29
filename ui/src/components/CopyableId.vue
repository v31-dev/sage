<script setup lang="ts">
import CopyButton from '@/components/CopyButton.vue'

// What tells a container or a volume from another of the same name; `labelled` where nothing beside it says it is an ID.
const props = defineProps<{ id: string; labelled?: boolean }>()
</script>

<template>
  <span class="inline-flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
    <span v-if="props.labelled">ID:</span>
    <span class="break-all font-mono" data-id>{{ props.id }}</span>
    <CopyButton :text="props.id" place="text" />
  </span>
</template>

<script setup lang="ts">
import { Edit } from '@lucide/vue'
import IconButton from '@/components/IconButton.vue'

defineProps<{ saving: boolean; disabledReason?: string }>()
</script>

<template>
  <IconButton
    :icon="Edit"
    label="Edit"
    :loading="saving"
    :disabled="saving || !!disabledReason"
    :tooltip="saving ? 'Saving changes…' : disabledReason"
  />
</template>

<script setup lang="ts">
import { toast } from 'vue-sonner'
import { CircleStop } from 'lucide-vue-next'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import { cancelBuild } from '@/services/api'

const props = defineProps<{
  project: string
  application: string
  applicationLabel: string
  taskId: string
}>()

const emit = defineEmits<{
  cancelled: [outcome: 'removed' | 'cancelling']
}>()

async function onConfirm() {
  const { outcome } = await cancelBuild(props.project, props.application, props.taskId)
  toast.success(outcome === 'cancelling' ? 'Cancelling build' : 'Build cancelled')
  emit('cancelled', outcome)
}
</script>

<template>
  <ConfirmationButton
    triggerText="Cancel"
    confirmText="Cancel build"
    title="Cancel build"
    :body="`The build of ${props.applicationLabel} stops, and the containers waiting for it keep running what they run now.`"
    :icon="CircleStop"
    triggerVariant="outline"
    destructive
    :onConfirm="onConfirm"
  />
</template>

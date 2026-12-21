<script setup lang="ts">
import { toast } from 'vue-sonner'
import { CircleStop } from '@lucide/vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import { cancelBuild } from '@/services/api'

const props = defineProps<{
  project: string
  application: string
  applicationLabel: string
  taskId: string
}>()

const emit = defineEmits<{
  cancelled: [taskId: string, outcome: 'removed' | 'cancelling']
}>()

async function onConfirm() {
  const { project, application, taskId } = props
  const { outcome } = await cancelBuild(project, application, taskId)
  toast.success(outcome === 'cancelling' ? 'Cancelling build' : 'Build cancelled')
  emit('cancelled', taskId, outcome)
}
</script>

<template>
  <ConfirmationButton
    :key="props.taskId"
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

<script setup lang="ts">
import { Trash } from '@lucide/vue'
import { toast } from 'vue-sonner'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import { deleteProject, type Project } from '@/services/api'

const props = defineProps<{
  project: Project
}>()

const emit = defineEmits<{
  changed: []
}>()

async function onConfirmDelete() {
  await deleteProject(props.project.name)
  toast.success(`Project ${props.project.name} deleted`)
  emit('changed')
}
</script>

<template>
  <ConfirmationButton
    triggerText="Delete"
    title="Delete Project"
    body="Are you sure you want to delete this project? This action cannot be undone."
    :description="props.project.name"
    :icon="Trash"
    icon-only
    destructive
    :disabled="props.project.application_count > 0"
    disabledReason="A project with applications can't be deleted."
    :onConfirm="onConfirmDelete"
  />
</template>

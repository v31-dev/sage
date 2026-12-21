<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Field, FieldError, FieldGroup, FieldLabel, FieldSet } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { Textarea } from '@/components/ui/textarea'
import CustomInput from '@/components/CustomInput.vue'
import FieldLabelHelp from '@/components/FieldLabelHelp.vue'
import EditButton from '@/components/EditButton.vue'
import { type Project, updateProject } from '@/services/api'
import { useAppStore } from '@/stores/app'

const props = defineProps<{
  project: Project
}>()

const emit = defineEmits<{
  changed: []
}>()
const appStore = useAppStore()

const isOpen = ref(false)
const envHelp =
  'KEY=VALUE pairs, one per line\nComments with # are allowed\nVALUE can be string quoted\n' +
  '${global.KEY} reads the global environment, ${project.KEY} a line above\n' +
  "Keep tokens here for its applications' GIT_AUTH_TOKEN or DOCKER_AUTH_CONFIG to refer to"
const editForm = ref({
  label: '',
  description: '',
  env: '',
})
const errorMessage = ref('')
const isSubmitting = ref(false)
const readOnly = computed(() => isSubmitting.value || !!appStore.changesRefusal)

function openDialog() {
  editForm.value = {
    label: props.project.label || '',
    description: props.project.description || '',
    env: props.project.env || '',
  }
  errorMessage.value = ''
  isOpen.value = true
}

async function handleUpdate() {
  if (readOnly.value) return
  errorMessage.value = ''
  if (!editForm.value.label.trim()) {
    errorMessage.value = 'Project label is required'
    return
  }

  try {
    isSubmitting.value = true
    await updateProject(props.project.name, {
      label: editForm.value.label.trim(),
      description: editForm.value.description || null,
      env: editForm.value.env || null,
    })
    isOpen.value = false
    toast.success('Project updated')
    emit('changed')
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Failed to update project'
  } finally {
    isSubmitting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <EditButton :saving="isSubmitting" @click="openDialog" />
    </DialogTrigger>
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>Edit Project</DialogTitle>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field>
            <FieldLabel :for="`edit-project-label-${props.project.name}`">Label</FieldLabel>
            <Input
              :id="`edit-project-label-${props.project.name}`"
              v-model="editForm.label"
              :readonly="readOnly"
              placeholder="e.g. Storefront"
            />
          </Field>
          <Field>
            <FieldLabel :for="`edit-project-description-${props.project.name}`">
              Description (optional)
            </FieldLabel>
            <Textarea
              :id="`edit-project-description-${props.project.name}`"
              v-model="editForm.description"
              :readonly="readOnly"
              placeholder="e.g. Customer-facing web apps and APIs"
              class="resize-none"
            />
          </Field>
          <Field>
            <FieldLabelHelp :for="`edit-project-env-${props.project.name}`" :help="envHelp">
              Environment Variables (optional)
            </FieldLabelHelp>
            <CustomInput
              :id="`edit-project-env-${props.project.name}`"
              v-model="editForm.env"
              :readonly="readOnly"
              type="textarea"
              secret
              placeholder="e.g. LOG_LEVEL=info"
              class="resize-none"
            />
          </Field>
          <Field v-if="!isSubmitting && (appStore.changesRefusal || errorMessage)">
            <FieldError>{{ appStore.changesRefusal || errorMessage }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="isSubmitting"
          @click="isOpen = false"
        >
          Cancel
        </Button>
        <Button size="sm" :disabled="readOnly" @click="handleUpdate">
          <Spinner v-if="isSubmitting" class="animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

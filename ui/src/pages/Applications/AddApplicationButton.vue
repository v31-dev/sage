<script setup lang="ts">
import { ref } from 'vue'
import { Plus } from 'lucide-vue-next'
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
import IconButton from '@/components/IconButton.vue'
import { createApplication, type Project } from '@/services/api'

const props = defineProps<{
  project: Project
}>()

const emit = defineEmits<{
  changed: []
}>()

const isOpen = ref(false)
const formData = ref({
  label: '',
  description: '',
})
const errorMessage = ref('')
const isSubmitting = ref(false)

function openDialog() {
  formData.value = { label: '', description: '' }
  errorMessage.value = ''
  isOpen.value = true
}

async function handleCreate() {
  errorMessage.value = ''

  if (!formData.value.label.trim()) {
    errorMessage.value = 'Application label is required'
    return
  }

  try {
    isSubmitting.value = true
    await createApplication(props.project.name, {
      label: formData.value.label.trim(),
      description: formData.value.description.trim() || null,
    })
    isOpen.value = false
    toast.success(`Application ${formData.value.label.trim()} created`)
    emit('changed')
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Failed to create application'
  } finally {
    isSubmitting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <IconButton :icon="Plus" label="New Application" @click="openDialog" />
    </DialogTrigger>
    <DialogContent class="sm:max-w-[500px]">
      <DialogHeader>
        <DialogTitle>New Application</DialogTitle>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field>
            <FieldLabel :for="`add-app-label-${props.project.name}`">Label</FieldLabel>
            <Input
              :id="`add-app-label-${props.project.name}`"
              v-model="formData.label"
              placeholder="e.g. Web API"
            />
          </Field>
          <Field>
            <FieldLabel :for="`add-app-description-${props.project.name}`">
              Description (optional)
            </FieldLabel>
            <Textarea
              :id="`add-app-description-${props.project.name}`"
              v-model="formData.description"
              placeholder="e.g. Main HTTP backend"
              class="resize-none"
            />
          </Field>
          <Field v-if="errorMessage">
            <FieldError>{{ errorMessage }}</FieldError>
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
        <Button size="sm" :disabled="isSubmitting" @click="handleCreate">
          <Spinner v-if="isSubmitting" class="animate-spin" />
          Create
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

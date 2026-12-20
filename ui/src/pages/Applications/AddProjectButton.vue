<script setup lang="ts">
import { computed, ref } from 'vue'
import { Plus } from '@lucide/vue'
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
import { createProject } from '@/services/api'
import { useAppStore } from '@/stores/app'

const emit = defineEmits<{
  changed: []
}>()
const appStore = useAppStore()

const isOpen = ref(false)
const isSubmitting = ref(false)
const readOnly = computed(() => isSubmitting.value || !!appStore.changesRefusal)
const formData = ref({
  label: '',
  description: '',
})
const errorMessage = ref('')

function openDialog() {
  formData.value = { label: '', description: '' }
  errorMessage.value = ''
  isOpen.value = true
}

async function handleCreate() {
  if (readOnly.value) return
  errorMessage.value = ''
  if (!formData.value.label.trim()) {
    errorMessage.value = 'Project label is required'
    return
  }

  try {
    isSubmitting.value = true
    await createProject({
      label: formData.value.label.trim(),
      description: formData.value.description.trim() || null,
    })
    isOpen.value = false
    toast.success(`Project ${formData.value.label.trim()} created`)
    emit('changed')
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Failed to create project'
  } finally {
    isSubmitting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <Button size="sm" @click="openDialog">
        <Plus />
        <span class="max-sm:sr-only">New Project</span>
      </Button>
    </DialogTrigger>
    <DialogContent class="sm:max-w-[440px]">
      <DialogHeader>
        <DialogTitle>New Project</DialogTitle>
      </DialogHeader>
      <FieldSet :disabled="readOnly">
        <FieldGroup>
          <Field>
            <FieldLabel for="create-project-label">Label</FieldLabel>
            <Input
              id="create-project-label"
              v-model="formData.label"
              placeholder="e.g. Storefront"
            />
          </Field>
          <Field>
            <FieldLabel for="create-project-description">Description (optional)</FieldLabel>
            <Textarea
              id="create-project-description"
              v-model="formData.description"
              placeholder="e.g. Customer-facing web apps and APIs"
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
        <Button size="sm" :disabled="readOnly" @click="handleCreate">
          <Spinner v-if="isSubmitting" class="animate-spin" />
          Create
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

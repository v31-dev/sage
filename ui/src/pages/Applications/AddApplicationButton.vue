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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import { Textarea } from '@/components/ui/textarea'
import FieldLabelHelp from '@/components/FieldLabelHelp.vue'
import IconButton from '@/components/IconButton.vue'
import { createApplication, type Project } from '@/services/api'
import { useAppStore } from '@/stores/app'

const props = defineProps<{
  project: Project
}>()

const emit = defineEmits<{
  changed: []
}>()

const appStore = useAppStore()

// What it runs comes with it, so it can be deployed as soon as it has a container.
const blank = () => ({
  label: '',
  description: '',
  type: 'docker' as 'docker' | 'git',
  image: '',
  repo: '',
  path: 'Dockerfile',
})

const isOpen = ref(false)
const formData = ref(blank())
const errorMessage = ref('')
const isSubmitting = ref(false)
const readOnly = computed(() => isSubmitting.value || !!appStore.changesRefusal)

function openDialog() {
  formData.value = blank()
  errorMessage.value = ''
  isOpen.value = true
}

async function handleCreate() {
  if (readOnly.value) return
  errorMessage.value = ''

  const { label, description, type, image, repo, path } = formData.value
  if (!label.trim()) {
    errorMessage.value = 'Application label is required'
    return
  }
  if (type === 'docker' && !image.trim()) {
    errorMessage.value = 'Image is required'
    return
  }
  if (type === 'git' && !(repo.trim() && path.trim())) {
    errorMessage.value = 'Repository and path are required'
    return
  }

  try {
    isSubmitting.value = true
    await createApplication(props.project.name, {
      label: label.trim(),
      description: description.trim() || null,
      type,
      ...(type === 'docker' ? { image: image.trim() } : { repo: repo.trim(), path: path.trim() }),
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
      <FieldSet :disabled="readOnly">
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
          <Field>
            <FieldLabel :for="`add-app-type-${props.project.name}`">Type</FieldLabel>
            <Select v-model="formData.type" :disabled="readOnly">
              <SelectTrigger :id="`add-app-type-${props.project.name}`">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="docker">Docker</SelectItem>
                <SelectItem value="git">Git</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field v-if="formData.type === 'docker'">
            <FieldLabel :for="`add-app-image-${props.project.name}`">Image</FieldLabel>
            <Input
              :id="`add-app-image-${props.project.name}`"
              v-model="formData.image"
              placeholder="e.g. nginx:alpine"
            />
          </Field>
          <template v-else>
            <Field>
              <FieldLabelHelp
                :for="`add-app-repo-${props.project.name}`"
                help="https://github.com/user/repo.git<?#branch><?:sub-directory>"
              >
                Repository
              </FieldLabelHelp>
              <Input
                :id="`add-app-repo-${props.project.name}`"
                v-model="formData.repo"
                placeholder="e.g. https://github.com/user/repo.git"
              />
            </Field>
            <Field>
              <FieldLabelHelp :for="`add-app-path-${props.project.name}`" help="Dockerfile">
                Path
              </FieldLabelHelp>
              <Input :id="`add-app-path-${props.project.name}`" v-model="formData.path" />
            </Field>
          </template>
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

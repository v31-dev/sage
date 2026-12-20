<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Field, FieldGroup, FieldLabel, FieldSet, FieldError } from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'
import FieldLabelHelp from '@/components/FieldLabelHelp.vue'

import {
  type Application,
  type ApplicationFile,
  createApplicationFile,
  updateApplicationFile,
} from '@/services/api'
import { useAppStore } from '@/stores/app'

// Adds a file to the application, or edits `file` when given.
interface Props {
  application: Application
  file?: ApplicationFile
  loadApplication: () => Promise<void>
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { required: true })
const appStore = useAppStore()

const contentHelp =
  'Mounted read-only in each container, readable by any user\n' +
  '${global.KEY}, ${project.KEY} and ${app.KEY} read the global, project and application environment\n' +
  'Any other $ or ${…} is kept as written'

const id = props.file ? `edit-file-${props.file.id}` : 'file'
const form = ref({ path: '', content: '' })
const error = ref('')
const submitting = defineModel<boolean>('saving', { default: false })
const readOnly = computed(() => submitting.value || !!appStore.changesRefusal)

watch(
  open,
  isOpen => {
    if (!isOpen) return
    form.value = { path: props.file?.path ?? '', content: props.file?.content ?? '' }
    error.value = ''
  },
  { immediate: true }
)

async function save() {
  if (readOnly.value) return
  error.value = ''
  const { project, name } = props.application
  try {
    submitting.value = true
    if (props.file) {
      await updateApplicationFile(project.name, name, props.file.id, form.value)
    } else {
      await createApplicationFile(project.name, name, form.value)
    }
    await props.loadApplication()
    open.value = false
    toast.success(props.file ? 'File updated' : 'File added')
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to save the file'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="sm:max-w-[640px]">
      <DialogHeader>
        <DialogTitle>{{ props.file ? 'Edit File' : 'Add File' }}</DialogTitle>
        <DialogDescription>{{ props.application.name }}</DialogDescription>
      </DialogHeader>
      <FieldSet :disabled="readOnly">
        <FieldGroup>
          <Field>
            <FieldLabel :for="`${id}-path`">Path</FieldLabel>
            <Input
              :id="`${id}-path`"
              v-model="form.path"
              class="font-mono"
              placeholder="e.g. /etc/nginx/conf.d/default.conf"
            />
          </Field>
          <Field>
            <FieldLabelHelp :for="`${id}-content`" :help="contentHelp">Content</FieldLabelHelp>
            <Textarea
              :id="`${id}-content`"
              v-model="form.content"
              class="h-72 resize-none font-mono text-xs"
              spellcheck="false"
            />
          </Field>
          <Field v-if="!submitting && (appStore.changesRefusal || error)">
            <FieldError>{{ appStore.changesRefusal || error }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="submitting"
          @click="open = false"
        >
          Cancel
        </Button>
        <Button size="sm" :disabled="readOnly || !form.path.trim()" @click="save">
          <Spinner v-if="submitting" class="animate-spin" />
          {{ props.file ? 'Save' : 'Add' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

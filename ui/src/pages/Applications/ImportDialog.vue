<script setup lang="ts">
import { ref, watch } from 'vue'
import { FileUp } from '@lucide/vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, FieldError, FieldGroup, FieldLabel, FieldSet } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'

// Imports an export file of a project or an application (`kind`) under a label, prefilled with the file's; the rest,
// its description included, comes from the file. The file is only parsed here; the manager checks what it holds.
interface Props {
  title: string
  description?: string
  kind: 'project' | 'application'
  onImport: (fields: { label: string; file: unknown }) => Promise<void>
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { required: true })

const picker = ref<HTMLInputElement>()
const file = ref<unknown>(null)
const fileName = ref('')
const label = ref('')
const importing = ref(false)
const error = ref('')

watch(open, value => {
  if (!value) return
  file.value = null
  fileName.value = ''
  label.value = ''
  error.value = ''
})

async function onPick(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files?.[0]
  input.value = ''
  if (!picked) return
  error.value = ''
  fileName.value = picked.name
  try {
    file.value = JSON.parse(await picked.text())
  } catch {
    file.value = null
    error.value = "The file isn't JSON."
    return
  }
  const content = (file.value as Record<string, unknown> | null)?.[props.kind] as
    { label?: unknown } | undefined
  if (typeof content?.label === 'string') label.value = content.label
}

async function onClickImport() {
  importing.value = true
  error.value = ''
  try {
    await props.onImport({ label: label.value, file: file.value })
    open.value = false
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Import failed'
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>{{ props.title }}</DialogTitle>
        <DialogDescription v-if="props.description">{{ props.description }}</DialogDescription>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field>
            <FieldLabel>File</FieldLabel>
            <div class="flex items-center gap-3">
              <Button size="sm" variant="outline" @click="picker?.click()">
                <FileUp />Choose file
              </Button>
              <span class="truncate text-sm text-muted-foreground">
                {{ fileName || 'No file chosen' }}
              </span>
            </div>
            <input
              ref="picker"
              type="file"
              accept=".json,application/json"
              class="hidden"
              data-import-file
              @change="onPick"
            />
          </Field>
          <Field>
            <FieldLabel for="import-label">Label</FieldLabel>
            <Input id="import-label" v-model="label" />
          </Field>
          <Field>
            <p class="text-sm text-muted-foreground">
              Variables come without their values, files come as written, and volumes start empty.
            </p>
          </Field>
          <Field v-if="error">
            <FieldError>{{ error }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="importing"
          @click="open = false"
        >
          Cancel
        </Button>
        <Button size="sm" :disabled="importing || !file || !label.trim()" @click="onClickImport">
          <Spinner v-if="importing" class="animate-spin" />
          Import
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

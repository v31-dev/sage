<script setup lang="ts">
import { computed, ref, watch } from 'vue'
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import ApplicationChoice from '@/components/ApplicationChoice.vue'
import { useAppStore } from '@/stores/app'

// Clones a project, with the applications chosen of `applications` (all at first, and at least one when it has
// any), or an application into the project chosen of `projects` (`project` at first), under a label that starts as
// the source's.
interface Props {
  title: string
  description: string
  label: string
  applications?: { name: string; label: string }[]
  projects?: { name: string; label: string }[]
  project?: string
  onClone: (fields: { label: string; applications: string[]; project: string }) => Promise<void>
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { required: true })
const appStore = useAppStore()

const labelInput = ref('')
const chosen = ref<string[]>([])
const target = ref('')
const cloning = ref(false)
const error = ref('')
const readOnly = computed(() => cloning.value || !!appStore.changesRefusal)

watch(open, value => {
  if (!value) return
  labelInput.value = props.label
  chosen.value = (props.applications ?? []).map(application => application.name)
  target.value = props.project ?? ''
  error.value = ''
})

async function onClickClone() {
  if (readOnly.value) return
  cloning.value = true
  error.value = ''
  try {
    await props.onClone({
      label: labelInput.value,
      applications: chosen.value,
      project: target.value,
    })
    open.value = false
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Clone failed'
  } finally {
    cloning.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>{{ props.title }}</DialogTitle>
        <DialogDescription>{{ props.description }}</DialogDescription>
      </DialogHeader>
      <FieldSet :disabled="readOnly">
        <FieldGroup>
          <Field>
            <FieldLabel for="clone-label">Label</FieldLabel>
            <Input id="clone-label" v-model="labelInput" />
          </Field>
          <Field v-if="props.projects">
            <FieldLabel for="clone-project">Project</FieldLabel>
            <Select v-model="target" :disabled="readOnly">
              <SelectTrigger id="clone-project">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem v-for="item in props.projects" :key="item.name" :value="item.name">
                  {{ item.label }}
                </SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <ApplicationChoice
            v-if="props.applications?.length"
            id="clone"
            v-model="chosen"
            :applications="props.applications"
            :disabled="readOnly"
          />
          <Field>
            <p class="text-sm text-muted-foreground">
              Variables come without their values, files come as written, and volumes start empty.
            </p>
          </Field>
          <Field v-if="!cloning && (appStore.changesRefusal || error)">
            <FieldError>{{ appStore.changesRefusal || error }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button size="sm" type="button" variant="outline" :disabled="cloning" @click="open = false">
          Cancel
        </Button>
        <Button
          size="sm"
          :disabled="
            readOnly ||
            !labelInput.trim() ||
            (!!props.applications?.length && !chosen.length) ||
            (!!props.projects && !target)
          "
          @click="onClickClone"
        >
          <Spinner v-if="cloning" class="animate-spin" />
          Clone
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

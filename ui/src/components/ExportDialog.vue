<script setup lang="ts">
import { ref, watch } from 'vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Field,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSet,
} from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'

// Exports a project, with the applications chosen of `applications` (all at first, and at least one when it has
// any), or an application, which passes none.
interface Props {
  title: string
  description: string
  applications?: { name: string; label: string }[]
  onExport: (applications: string[]) => Promise<void>
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { required: true })

const chosen = ref<string[]>([])
const exporting = ref(false)
const error = ref('')

watch(open, value => {
  if (!value) return
  chosen.value = (props.applications ?? []).map(application => application.name)
  error.value = ''
})

function toggle(name: string, checked: boolean | 'indeterminate') {
  chosen.value =
    checked === true
      ? [...chosen.value, name]
      : chosen.value.filter(chosenName => chosenName !== name)
}

async function onClickExport() {
  exporting.value = true
  try {
    await props.onExport(chosen.value)
    open.value = false
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Export failed'
  } finally {
    exporting.value = false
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
      <FieldSet>
        <FieldGroup>
          <FieldSet v-if="props.applications?.length">
            <FieldLegend variant="label">Applications</FieldLegend>
            <FieldGroup class="gap-3">
              <Field
                v-for="application in props.applications"
                :key="application.name"
                orientation="horizontal"
              >
                <Checkbox
                  :id="`export-${application.name}`"
                  :model-value="chosen.includes(application.name)"
                  @update:model-value="toggle(application.name, $event)"
                />
                <FieldLabel :for="`export-${application.name}`" class="font-normal">
                  {{ application.label }}
                </FieldLabel>
              </Field>
            </FieldGroup>
          </FieldSet>
          <Field>
            <p class="text-sm text-muted-foreground">
              Variables are exported without their values, and volume data isn't included.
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
          :disabled="exporting || (!!props.applications?.length && !chosen.length)"
          @click="onClickExport"
        >
          <Spinner v-if="exporting" class="animate-spin" />
          Export
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

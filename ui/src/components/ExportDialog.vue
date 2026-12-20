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
import { Field, FieldError, FieldGroup, FieldSet } from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'
import ApplicationChoice from '@/components/ApplicationChoice.vue'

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
          <ApplicationChoice
            v-if="props.applications?.length"
            id="export"
            v-model="chosen"
            :applications="props.applications"
          />
          <Field>
            <p class="text-sm text-muted-foreground">
              Variables, build arguments and build secrets are exported as names only, leaving out
              everything after the =, references too. Files are exported as written. Volume data
              isn't included.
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
          :disabled="exporting"
          @click="open = false"
        >
          Cancel
        </Button>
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

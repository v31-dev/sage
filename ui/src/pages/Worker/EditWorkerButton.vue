<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldSet,
} from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import EditButton from '@/components/EditButton.vue'
import { type Worker, updateWorker } from '@/services/api'
import { useAppStore } from '@/stores/app'

interface Props {
  worker: Worker
  loadWorkerStatus: () => Promise<void>
}

const props = defineProps<Props>()
const appStore = useAppStore()

const isOpen = ref(false)
const subdomain = ref('')
const builds = ref(false)
const errorMessage = ref('')
const isSubmitting = ref(false)
const readOnly = computed(() => isSubmitting.value || !!appStore.changesRefusal)

function openDialog() {
  subdomain.value = props.worker.subdomain ?? ''
  builds.value = props.worker.builds
  errorMessage.value = ''
  isOpen.value = true
}

async function onConfirm() {
  if (readOnly.value) return
  errorMessage.value = ''
  try {
    isSubmitting.value = true
    await updateWorker(props.worker.hostname, {
      subdomain: subdomain.value.trim(),
      builds: builds.value,
    })
    await props.loadWorkerStatus()
    isOpen.value = false
    toast.success(`Worker ${props.worker.hostname} updated`)
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Failed to update worker'
  } finally {
    isSubmitting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <EditButton
        :saving="isSubmitting"
        :disabled-reason="
          props.worker.view.status === 'removing' ? 'This worker is being removed.' : undefined
        "
        @click="openDialog"
      />
    </DialogTrigger>
    <DialogContent class="sm:max-w-[500px]">
      <DialogHeader>
        <DialogTitle>Edit Worker</DialogTitle>
        <DialogDescription>{{ props.worker.hostname }}</DialogDescription>
      </DialogHeader>
      <FieldSet :disabled="readOnly">
        <FieldGroup>
          <Field>
            <FieldLabel for="worker-edit-subdomain"> Subdomain </FieldLabel>
            <Input id="worker-edit-subdomain" v-model="subdomain" placeholder="e.g. eu1" />
            <FieldDescription>
              The worker's internal names are under it. Lowercase letters, digits and dashes, unique
              to this worker.
            </FieldDescription>
            <FieldDescription>
              Changing it renames the worker's internal addresses; the new ones work once they are
              set up. Setting up names counts toward Let's Encrypt's limits for this domain.
            </FieldDescription>
          </Field>
          <Field orientation="horizontal" data-builds>
            <Checkbox id="worker-edit-builds" v-model="builds" :disabled="readOnly" />
            <FieldContent>
              <FieldLabel for="worker-edit-builds">Builds</FieldLabel>
              <FieldDescription>
                Builds the images of applications deployed from a Git repository, and keeps them for
                the other workers. Builds share the memory of this worker's applications.
              </FieldDescription>
            </FieldContent>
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
        <Button size="sm" :disabled="readOnly" @click="onConfirm">
          <Spinner v-if="isSubmitting" class="animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

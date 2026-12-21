<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Plus } from '@lucide/vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, FieldGroup, FieldLabel, FieldSet, FieldError } from '@/components/ui/field'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'

import { type Application, createContainer } from '@/services/api'
import { useAppStore } from '@/stores/app'

interface Props {
  application: Application
  loadApplication: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})
const appStore = useAppStore()

const isAddContainerDialogOpen = ref(false)
// The workers in the app store's list that hold no container of the application and are not being removed.
const availableWorkers = computed(() =>
  (appStore.workers ?? []).filter(
    worker =>
      worker.view.status !== 'removing' &&
      !props.application.containers.some(container => container.worker.hostname === worker.hostname)
  )
)
const selectedWorker = ref('')
const selectedIsAvailable = computed(() =>
  availableWorkers.value.some(worker => worker.hostname === selectedWorker.value)
)
const selectionError = computed(() =>
  selectedWorker.value && !selectedIsAvailable.value
    ? 'The selected worker is no longer available.'
    : ''
)
const addContainerErrorMessage = ref('')
const isClickedAddContainerConfirm = ref(false)
const readOnly = computed(() => isClickedAddContainerConfirm.value || !!appStore.changesRefusal)

function openAddContainerDialog() {
  addContainerErrorMessage.value = appStore.workersError ? 'Failed to load available workers' : ''
  selectedWorker.value = availableWorkers.value[0]?.hostname ?? ''
  isAddContainerDialogOpen.value = true
}

async function onClickAddContainerConfirm() {
  if (readOnly.value) return
  addContainerErrorMessage.value = ''

  if (!selectedIsAvailable.value) {
    if (!selectedWorker.value) addContainerErrorMessage.value = 'Please select a worker'
    return
  }

  try {
    isClickedAddContainerConfirm.value = true
    await createContainer(props.application.project.name, props.application.name, {
      worker: selectedWorker.value,
    })
    await props.loadApplication()
    isAddContainerDialogOpen.value = false
    toast.success('Container added')
  } catch (err) {
    addContainerErrorMessage.value = err instanceof Error ? err.message : 'Failed to add container'
  } finally {
    isClickedAddContainerConfirm.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isAddContainerDialogOpen">
    <DialogTrigger asChild>
      <Button size="sm" class="gap-2" @click="openAddContainerDialog">
        <Plus :size="20" />
        Add Container
      </Button>
    </DialogTrigger>
    <DialogContent class="sm:max-w-[400px]">
      <DialogHeader>
        <DialogTitle>Add Container</DialogTitle>
        <DialogDescription>
          {{ props.application.name }}
        </DialogDescription>
      </DialogHeader>
      <FieldSet :disabled="readOnly">
        <FieldGroup>
          <Field>
            <FieldLabel for="worker-select"> Select Worker </FieldLabel>
            <Select
              :model-value="selectedIsAvailable ? selectedWorker : ''"
              :disabled="readOnly || availableWorkers.length === 0"
              @update:model-value="
                value => (selectedWorker = typeof value === 'string' ? value : '')
              "
            >
              <SelectTrigger id="worker-select">
                <SelectValue
                  :placeholder="
                    availableWorkers.length === 0 ? 'No workers available' : 'Choose a worker...'
                  "
                />
              </SelectTrigger>
              <SelectContent>
                <SelectItem
                  v-for="worker in availableWorkers"
                  :key="worker.hostname"
                  :value="worker.hostname"
                >
                  {{ worker.hostname }}
                </SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field
            v-if="
              !isClickedAddContainerConfirm &&
              (appStore.changesRefusal || selectionError || addContainerErrorMessage)
            "
          >
            <FieldError>{{
              appStore.changesRefusal || selectionError || addContainerErrorMessage
            }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="isClickedAddContainerConfirm"
          @click="isAddContainerDialogOpen = false"
        >
          Cancel
        </Button>
        <Button
          size="sm"
          :disabled="readOnly || !selectedIsAvailable"
          @click="onClickAddContainerConfirm"
        >
          <Spinner v-if="isClickedAddContainerConfirm" class="animate-spin" />
          Add
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

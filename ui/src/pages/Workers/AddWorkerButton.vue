<script setup lang="ts">
import { computed, ref } from 'vue'
import { Plus } from '@lucide/vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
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
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldSet,
} from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { addWorker } from '@/services/api'
import { useAppStore } from '@/stores/app'

const appStore = useAppStore()
const isOpen = ref(false)
const host = ref('')
const subdomain = ref('')
const errorMessage = ref('')
const isSubmitting = ref(false)
const readOnly = computed(() => isSubmitting.value || !!appStore.changesRefusal)

function openDialog() {
  host.value = ''
  subdomain.value = ''
  errorMessage.value = ''
  isOpen.value = true
}

async function onConfirm() {
  if (readOnly.value) return
  errorMessage.value = ''

  if (!host.value.trim()) {
    errorMessage.value = 'Name or IP is required'
    return
  }
  if (!subdomain.value.trim()) {
    errorMessage.value = 'Subdomain is required'
    return
  }

  try {
    isSubmitting.value = true
    const { hostname } = await addWorker({
      host: host.value.trim(),
      subdomain: subdomain.value.trim(),
    })
    isOpen.value = false
    toast.success(`Adding worker ${hostname}`)
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : 'Failed to add worker'
  } finally {
    isSubmitting.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isOpen">
    <DialogTrigger asChild>
      <Button size="sm" class="gap-2" @click="openDialog">
        <Plus :size="20" />
        Add Worker
      </Button>
    </DialogTrigger>
    <DialogContent class="sm:max-w-[500px]">
      <DialogHeader>
        <DialogTitle>Add Worker</DialogTitle>
        <DialogDescription>
          A machine on your tailnet that Sage can reach over SSH, with Docker installed. One that
          another Sage manages is refused: delete it from that Sage first. So is one already set up
          as another worker here.
        </DialogDescription>
      </DialogHeader>
      <FieldSet :disabled="readOnly">
        <FieldGroup>
          <Field>
            <FieldLabel for="worker-host"> Name in Tailscale or IP </FieldLabel>
            <Input id="worker-host" v-model="host" placeholder="e.g. worker-1 or 100.64.0.2" />
          </Field>
          <Field>
            <FieldLabel for="worker-subdomain"> Subdomain </FieldLabel>
            <Input id="worker-subdomain" v-model="subdomain" placeholder="e.g. eu1" />
            <FieldDescription>
              The worker's internal names are under it, as in shop.eu1.int. Lowercase letters,
              digits and dashes, unique to this worker.
            </FieldDescription>
            <FieldDescription>
              Setting up its names counts toward Let's Encrypt's limits for this domain.
            </FieldDescription>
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
          Add
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldError, FieldGroup, FieldSet } from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'
import CustomInput from '@/components/CustomInput.vue'
import FieldLabelHelp from '@/components/FieldLabelHelp.vue'
import { fetchGlobalEnv, updateGlobalEnv } from '@/services/api'
import { useAppStore } from '@/stores/app'

// The global env, read each time the dialog opens.
const open = defineModel<boolean>('open', { required: true })
const appStore = useAppStore()

const envHelp =
  'KEY=VALUE pairs, one per line\nComments with # are allowed\nVALUE can be string quoted\n' +
  '${global.KEY} reads a line above\n' +
  "Keep tokens here for an application's GIT_AUTH_TOKEN or DOCKER_AUTH_CONFIG to refer to"
const env = ref('')
const loading = ref(true)
const loadError = ref<string | null>(null)
const saving = defineModel<boolean>('saving', { default: false })
const error = ref('')
const readOnly = computed(() => saving.value || !!appStore.changesRefusal)

let openings = 0

watch(
  open,
  value => {
    if (value) load()
  },
  { immediate: true }
)

async function load() {
  const opening = ++openings
  const current = () => opening === openings && open.value
  loading.value = true
  loadError.value = null
  error.value = ''
  try {
    const data = await fetchGlobalEnv()
    if (current()) env.value = data.env ?? ''
  } catch (err) {
    if (current())
      loadError.value =
        (err instanceof Error && err.message) || 'Failed to load the global environment'
  } finally {
    if (current()) loading.value = false
  }
}

async function onSave() {
  if (readOnly.value) return
  error.value = ''
  saving.value = true
  try {
    await updateGlobalEnv({ env: env.value || null })
    open.value = false
    toast.success('Global environment saved')
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to save the global environment'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>Global Environment</DialogTitle>
        <DialogDescription>
          Every project and application can refer to these as ${global.KEY}.
        </DialogDescription>
      </DialogHeader>
      <div v-if="loading" class="flex items-center gap-3 text-sm text-muted-foreground">
        <Spinner class="animate-spin" />
        Loading global environment…
      </div>
      <FieldError v-else-if="loadError">{{ loadError }}</FieldError>
      <FieldSet v-else>
        <FieldGroup>
          <Field>
            <FieldLabelHelp for="global-env" :help="envHelp">
              Environment Variables (optional)
            </FieldLabelHelp>
            <CustomInput
              id="global-env"
              v-model="env"
              :readonly="readOnly"
              type="textarea"
              secret
              placeholder="e.g. LOG_LEVEL=info"
              class="resize-none"
            />
          </Field>
          <Field v-if="!saving && (appStore.changesRefusal || error)">
            <FieldError>{{ appStore.changesRefusal || error }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button size="sm" type="button" variant="outline" :disabled="saving" @click="open = false">
          Cancel
        </Button>
        <Button v-if="loadError" size="sm" @click="load">Retry</Button>
        <Button v-else-if="!loading" size="sm" :disabled="readOnly" @click="onSave">
          <Spinner v-if="saving" class="animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

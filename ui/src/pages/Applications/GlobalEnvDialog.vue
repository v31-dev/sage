<script setup lang="ts">
import { ref, watch } from 'vue'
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

// The global env, read each time the dialog opens.
const open = defineModel<boolean>('open', { required: true })

const envHelp =
  'KEY=VALUE pairs, one per line\nComments with # are allowed\nVALUE can be string quoted\n' +
  '${global.KEY} reads a line above\n' +
  "Keep tokens here for an application's GIT_AUTH_TOKEN or DOCKER_AUTH_CONFIG to refer to"
const env = ref('')
const loading = ref(false)
const saving = ref(false)
const error = ref('')

watch(open, async value => {
  if (!value) return
  env.value = ''
  error.value = ''
  loading.value = true
  try {
    env.value = (await fetchGlobalEnv()).env || ''
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to load the global environment'
  } finally {
    loading.value = false
  }
})

async function onSave() {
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
      <FieldSet>
        <FieldGroup>
          <Field>
            <FieldLabelHelp for="global-env" :help="envHelp">
              Environment Variables (optional)
            </FieldLabelHelp>
            <CustomInput
              id="global-env"
              v-model="env"
              type="textarea"
              secret
              placeholder="e.g. LOG_LEVEL=info"
              class="resize-none"
              :disabled="loading"
            />
          </Field>
          <Field v-if="error">
            <FieldError>{{ error }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button size="sm" type="button" variant="outline" :disabled="saving" @click="open = false">
          Cancel
        </Button>
        <Button size="sm" :disabled="loading || saving" @click="onSave">
          <Spinner v-if="saving" class="animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

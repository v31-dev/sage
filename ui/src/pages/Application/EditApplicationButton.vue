<script lang="ts">
export const EMERGENCY_MODE_DESCRIPTION =
  'Containers deploy idle, without starting the application, so you can open a shell and fix their files.\n' +
  'Nothing is served meanwhile. Needs an image that includes the sleep command.'
</script>

<script setup lang="ts">
import { ref } from 'vue'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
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
import { Checkbox } from '@/components/ui/checkbox'
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldSet,
  FieldError,
} from '@/components/ui/field'
import { Spinner } from '@/components/ui/spinner'
import { toast } from 'vue-sonner'
import {
  Select,
  SelectItem,
  SelectContent,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import CustomInput from '@/components/CustomInput.vue'
import FieldLabelHelp from '@/components/FieldLabelHelp.vue'
import IconButton from '@/components/IconButton.vue'

import { type Application, type HealthCheck, updateApplication } from '@/services/api'
import { Edit } from 'lucide-vue-next'

interface Props {
  application: Application
  loadApplication: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})

const commonTooltip =
  'KEY=VALUE pairs, one per line\nComments with # are allowed\nVALUE can be string quoted\n' +
  '${SAGE_WORKER_HOSTNAME} resolves to the worker name\n${KEY} resolves to project env values\n'
const envTooltip = commonTooltip
const commandTooltip =
  "Overrides the image's default command, e.g. python -m http.server 8000\n" +
  '${KEY} resolves to project env values'
const buildSecretsTooltip =
  commonTooltip + 'Set GIT_AUTH_TOKEN=<token> to build a private repository'
const healthCommandTooltip =
  'Runs in a shell inside the container, e.g. curl -f http://localhost:8000/health || exit 1\n' +
  "Exits 0 when healthy\n$KEY reads the container's environment"
// Docker's own defaults, which a custom check starts from.
const HEALTH_DEFAULTS = { command: '', interval: 30, timeout: 30, retries: 3, start_period: 0 }
const HEALTH_NUMBERS = [
  { key: 'interval', label: 'Interval (seconds)' },
  { key: 'timeout', label: 'Timeout (seconds)' },
  { key: 'retries', label: 'Retries' },
  { key: 'start_period', label: 'Start period (seconds)' },
] as const
const memoryTooltip = 'The most memory the container may use, with no swap\nBlank for no limit'
const cpuTooltip = 'The CPUs the container may use, e.g. 0.5 for half of one\nBlank for no limit'
const isEditDialogOpen = ref(false)
const editFormData = ref({
  label: '',
  description: '',
  type: 'docker',
  image: '',
  repo: '',
  path: 'Dockerfile',
  env: '',
  args: '',
  build_secrets: '',
  command: '',
  health: 'image' as 'image' | HealthCheck['mode'],
  healthCheck: { ...HEALTH_DEFAULTS },
  memory: '' as number | '',
  memoryUnit: 'MB' as 'MB' | 'GB',
  cpus: '' as number | '',
  emergency_mode: false,
})
const editDialogErrorMessage = ref('')
const isClickedEditConfirm = ref(false)

function openEditDialog() {
  editFormData.value.label = props.application.label || ''
  editFormData.value.description = props.application.description || ''
  editFormData.value.type = props.application.type || 'docker'
  editFormData.value.image = props.application.image || ''
  editFormData.value.repo = props.application.repo || ''
  editFormData.value.path = props.application.path || 'Dockerfile'
  editFormData.value.env = props.application.env || ''
  editFormData.value.args = props.application.args || ''
  editFormData.value.build_secrets = props.application.build_secrets || ''
  editFormData.value.command = props.application.command || ''
  const check = props.application.health_check
  editFormData.value.health = check?.mode ?? 'image'
  editFormData.value.healthCheck = {
    ...HEALTH_DEFAULTS,
    ...(check?.mode === 'custom' ? check : {}),
  }
  const memory = props.application.memory_limit_mb
  editFormData.value.memoryUnit = memory && memory % 1024 === 0 ? 'GB' : 'MB'
  editFormData.value.memory =
    memory == null ? '' : editFormData.value.memoryUnit === 'GB' ? memory / 1024 : memory
  editFormData.value.cpus = props.application.cpu_limit ?? ''
  editFormData.value.emergency_mode = props.application.emergency_mode
  editDialogErrorMessage.value = ''
  isEditDialogOpen.value = true
}

async function handleUpdateApplication() {
  editDialogErrorMessage.value = ''

  try {
    isClickedEditConfirm.value = true
    await updateApplication(props.application.project.name, props.application.name, {
      label: editFormData.value.label || null,
      description: editFormData.value.description || null,
      type: editFormData.value.type || null,
      image: editFormData.value.image || null,
      repo: editFormData.value.repo || null,
      path: editFormData.value.path || null,
      command: editFormData.value.command || null,
      env: editFormData.value.env || null,
      args: editFormData.value.args || null,
      build_secrets: editFormData.value.build_secrets || null,
      health_check:
        editFormData.value.health === 'image'
          ? null
          : editFormData.value.health === 'none'
            ? { mode: 'none' }
            : { mode: 'custom', ...editFormData.value.healthCheck },
      memory_limit_mb:
        editFormData.value.memory === ''
          ? null
          : Math.round(
              editFormData.value.memory * (editFormData.value.memoryUnit === 'GB' ? 1024 : 1)
            ),
      cpu_limit: editFormData.value.cpus === '' ? null : editFormData.value.cpus,
      emergency_mode: editFormData.value.emergency_mode,
    })
    await props.loadApplication()
    isEditDialogOpen.value = false
    toast.success('Application updated successfully')
  } catch (err) {
    editDialogErrorMessage.value =
      err instanceof Error ? err.message : 'Failed to update application'
  } finally {
    isClickedEditConfirm.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isEditDialogOpen">
    <DialogTrigger asChild>
      <IconButton :icon="Edit" label="Edit" @click="openEditDialog" />
    </DialogTrigger>
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>Edit Application</DialogTitle>
        <DialogDescription>{{ application.name }}</DialogDescription>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field />
          <Field>
            <FieldLabel for="label"> Name </FieldLabel>
            <Input id="label" v-model="editFormData.label" />
          </Field>
          <Field>
            <FieldLabel for="description"> Description (optional) </FieldLabel>
            <Textarea id="description" v-model="editFormData.description" class="resize-none" />
          </Field>
          <Field>
            <FieldLabel for="type"> Type </FieldLabel>
            <Select id="type" v-model="editFormData.type">
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="docker" key="docker">Docker</SelectItem>
                <SelectItem value="git" key="git">Git</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field v-if="editFormData.type == 'docker'">
            <FieldLabel for="image"> Image </FieldLabel>
            <Input id="image" v-model="editFormData.image" />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp
              for="repo"
              help="https://github.com/user/repo.git<?#branch><?:sub-directory>"
            >
              Repository
            </FieldLabelHelp>
            <Input id="repo" v-model="editFormData.repo" />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp for="path" help="Dockerfile">Path</FieldLabelHelp>
            <Input id="path" v-model="editFormData.path" />
          </Field>
          <Field>
            <FieldLabelHelp for="command" :help="commandTooltip">Command (optional)</FieldLabelHelp>
            <Input id="command" v-model="editFormData.command" />
          </Field>
          <Field>
            <FieldLabel for="health"> Health Check </FieldLabel>
            <Select v-model="editFormData.health">
              <SelectTrigger id="health">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="image">Image's own</SelectItem>
                <SelectItem value="custom">Custom</SelectItem>
                <SelectItem value="none">None</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <template v-if="editFormData.health == 'custom'">
            <Field>
              <FieldLabelHelp for="health-command" :help="healthCommandTooltip">
                Health Check Command
              </FieldLabelHelp>
              <Input id="health-command" v-model="editFormData.healthCheck.command" />
            </Field>
            <div class="grid grid-cols-2 gap-3">
              <Field v-for="number in HEALTH_NUMBERS" :key="number.key">
                <FieldLabel :for="`health-${number.key}`"> {{ number.label }} </FieldLabel>
                <Input
                  :id="`health-${number.key}`"
                  type="number"
                  :min="number.key == 'start_period' ? 0 : 1"
                  v-model="editFormData.healthCheck[number.key]"
                />
              </Field>
            </div>
          </template>
          <div class="grid grid-cols-2 gap-3">
            <Field>
              <FieldLabelHelp for="memory-limit" :help="memoryTooltip">
                Memory Limit (optional)
              </FieldLabelHelp>
              <div class="flex gap-2">
                <Input
                  id="memory-limit"
                  type="number"
                  min="0"
                  step="any"
                  placeholder="e.g. 512"
                  v-model="editFormData.memory"
                />
                <Select v-model="editFormData.memoryUnit">
                  <SelectTrigger class="w-24" aria-label="Memory unit">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="MB">MB</SelectItem>
                    <SelectItem value="GB">GB</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </Field>
            <Field>
              <FieldLabelHelp for="cpu-limit" :help="cpuTooltip"
                >CPU Limit (optional)</FieldLabelHelp
              >
              <Input
                id="cpu-limit"
                type="number"
                min="0.1"
                step="0.1"
                placeholder="e.g. 0.5"
                v-model="editFormData.cpus"
              />
            </Field>
          </div>
          <Field>
            <FieldLabelHelp for="env" :help="envTooltip">
              Environment Variables (optional)
            </FieldLabelHelp>
            <CustomInput
              id="env"
              type="textarea"
              secret
              v-model="editFormData.env"
              class="resize-none"
            />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp for="args" :help="envTooltip">
              Build Arguments (optional)
            </FieldLabelHelp>
            <CustomInput
              id="args"
              type="textarea"
              secret
              v-model="editFormData.args"
              class="resize-none"
            />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp for="build_secrets" :help="buildSecretsTooltip">
              Build Secrets (optional)
            </FieldLabelHelp>
            <CustomInput
              id="build_secrets"
              type="textarea"
              secret
              v-model="editFormData.build_secrets"
              class="resize-none"
            />
          </Field>
          <Field orientation="horizontal" data-emergency-mode>
            <Checkbox id="emergency-mode" v-model="editFormData.emergency_mode" />
            <FieldContent>
              <FieldLabel for="emergency-mode">Emergency mode</FieldLabel>
              <FieldDescription>{{ EMERGENCY_MODE_DESCRIPTION }}</FieldDescription>
            </FieldContent>
          </Field>
          <Field>
            <FieldError v-if="editDialogErrorMessage">{{ editDialogErrorMessage }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          @click="isEditDialogOpen = false"
          :disabled="isClickedEditConfirm"
        >
          Cancel
        </Button>
        <Button size="sm" @click="handleUpdateApplication" :disabled="isClickedEditConfirm">
          <Spinner class="animate-spin" v-if="isClickedEditConfirm" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

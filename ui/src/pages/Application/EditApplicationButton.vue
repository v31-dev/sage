<script lang="ts">
export const EMERGENCY_MODE_DESCRIPTION =
  'Containers deploy idle, without starting the application, so you can open a shell and fix their files.\n' +
  'Nothing is served meanwhile. Needs an image that includes the sleep command.'
</script>

<script setup lang="ts">
import { computed, ref } from 'vue'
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
import EditButton from '@/components/EditButton.vue'

import { type Application, updateApplication } from '@/services/api'
import { useAppStore } from '@/stores/app'
import {
  applicationToForm,
  emptyApplicationForm,
  formToApplicationUpdate,
  HEALTH_NUMBERS,
} from './applicationForm'

interface Props {
  application: Application
  loadApplication: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})
const appStore = useAppStore()

const referencesTooltip =
  '${global.KEY}, ${project.KEY} and ${app.KEY} read the global, project and application environment'
const commonTooltip =
  'KEY=VALUE pairs, one per line\nComments with # are allowed\nVALUE can be string quoted\n' +
  referencesTooltip
const envTooltip =
  'KEY=VALUE pairs, one per line\nComments with # are allowed\nVALUE can be string quoted\n' +
  '${global.KEY} and ${project.KEY} read the global and project environment, ${app.KEY} a line above\n' +
  "DOCKER_AUTH_CONFIG=<a Docker config.json on one line> signs in to the image's registries, " +
  'never passed to the container'
const commandTooltip =
  "Overrides the image's default command, e.g. python -m http.server 8000\n" + referencesTooltip
const buildSecretsTooltip =
  commonTooltip +
  '\nGIT_AUTH_TOKEN=<token>, e.g. ${global.GITHUB_TOKEN}, builds a private repository'
const healthCommandTooltip =
  'Runs in a shell inside the container, e.g. curl -f http://localhost:8000/health || exit 1\n' +
  "Exits 0 when healthy\n$KEY reads the container's environment\n" +
  referencesTooltip
const memoryTooltip = 'The most memory the container may use, with no swap\nBlank for no limit'
const cpuTooltip = 'The CPUs the container may use, e.g. 0.5 for half of one\nBlank for no limit'
const isEditDialogOpen = ref(false)
const editFormData = ref(emptyApplicationForm())
const editDialogErrorMessage = ref('')
const isClickedEditConfirm = ref(false)
const readOnly = computed(() => isClickedEditConfirm.value || !!appStore.changesRefusal)

function openEditDialog() {
  editFormData.value = applicationToForm(props.application)
  editDialogErrorMessage.value = ''
  isEditDialogOpen.value = true
}

async function handleUpdateApplication() {
  if (readOnly.value) return
  editDialogErrorMessage.value = ''
  if (!editFormData.value.label.trim()) {
    editDialogErrorMessage.value = 'Application label is required'
    return
  }

  try {
    isClickedEditConfirm.value = true
    await updateApplication(
      props.application.project.name,
      props.application.name,
      formToApplicationUpdate(editFormData.value)
    )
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
      <EditButton :saving="isClickedEditConfirm" @click="openEditDialog" />
    </DialogTrigger>
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>Edit Application</DialogTitle>
        <DialogDescription>{{ application.name }}</DialogDescription>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field>
            <FieldLabel for="label"> Label </FieldLabel>
            <Input id="label" v-model="editFormData.label" :readonly="readOnly" />
          </Field>
          <Field>
            <FieldLabel for="description"> Description (optional) </FieldLabel>
            <Textarea
              id="description"
              v-model="editFormData.description"
              :readonly="readOnly"
              class="resize-none"
            />
          </Field>
          <Field>
            <FieldLabel for="type"> Type </FieldLabel>
            <Select v-model="editFormData.type" :disabled="readOnly">
              <SelectTrigger id="type">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem key="docker" value="docker">Docker</SelectItem>
                <SelectItem key="git" value="git">Git</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field v-if="editFormData.type == 'docker'">
            <FieldLabel for="image"> Image </FieldLabel>
            <Input id="image" v-model="editFormData.image" :readonly="readOnly" />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp
              for="repo"
              help="https://github.com/user/repo.git<?#branch><?:sub-directory>"
            >
              Repository
            </FieldLabelHelp>
            <Input id="repo" v-model="editFormData.repo" :readonly="readOnly" />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp for="path" help="Dockerfile">Path</FieldLabelHelp>
            <Input id="path" v-model="editFormData.path" :readonly="readOnly" />
          </Field>
          <Field>
            <FieldLabelHelp for="command" :help="commandTooltip">Command (optional)</FieldLabelHelp>
            <Input id="command" v-model="editFormData.command" :readonly="readOnly" />
          </Field>
          <Field>
            <FieldLabel for="health"> Health Check </FieldLabel>
            <Select v-model="editFormData.health" :disabled="readOnly">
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
              <Input
                id="health-command"
                v-model="editFormData.healthCheck.command"
                :readonly="readOnly"
              />
            </Field>
            <div class="grid grid-cols-2 gap-3">
              <Field v-for="number in HEALTH_NUMBERS" :key="number.key">
                <FieldLabel :for="`health-${number.key}`"> {{ number.label }} </FieldLabel>
                <Input
                  :id="`health-${number.key}`"
                  v-model="editFormData.healthCheck[number.key]"
                  :readonly="readOnly"
                  type="number"
                  :min="number.key == 'start_period' ? 0 : 1"
                />
              </Field>
            </div>
          </template>
          <div class="grid gap-3 sm:grid-cols-2">
            <Field>
              <FieldLabelHelp for="memory-limit" :help="memoryTooltip">
                Memory Limit (optional)
              </FieldLabelHelp>
              <div class="flex gap-2">
                <Input
                  id="memory-limit"
                  v-model="editFormData.memory"
                  :readonly="readOnly"
                  type="number"
                  min="0"
                  step="any"
                  placeholder="e.g. 512"
                />
                <Select v-model="editFormData.memoryUnit" :disabled="readOnly">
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
                v-model="editFormData.cpus"
                :readonly="readOnly"
                type="number"
                min="0.1"
                step="0.1"
                placeholder="e.g. 0.5"
              />
            </Field>
          </div>
          <Field>
            <FieldLabelHelp for="env" :help="envTooltip">
              Environment Variables (optional)
            </FieldLabelHelp>
            <CustomInput
              id="env"
              v-model="editFormData.env"
              :readonly="readOnly"
              type="textarea"
              secret
              class="resize-none"
            />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp for="args" :help="commonTooltip">
              Build Arguments (optional)
            </FieldLabelHelp>
            <CustomInput
              id="args"
              v-model="editFormData.args"
              :readonly="readOnly"
              type="textarea"
              secret
              class="resize-none"
            />
          </Field>
          <Field v-if="editFormData.type == 'git'">
            <FieldLabelHelp for="build_secrets" :help="buildSecretsTooltip">
              Build Secrets (optional)
            </FieldLabelHelp>
            <CustomInput
              id="build_secrets"
              v-model="editFormData.build_secrets"
              :readonly="readOnly"
              type="textarea"
              secret
              class="resize-none"
            />
          </Field>
          <Field orientation="horizontal" data-emergency-mode>
            <Checkbox
              id="emergency-mode"
              v-model="editFormData.emergency_mode"
              :disabled="readOnly"
            />
            <FieldContent>
              <FieldLabel for="emergency-mode">Emergency mode</FieldLabel>
              <FieldDescription>{{ EMERGENCY_MODE_DESCRIPTION }}</FieldDescription>
            </FieldContent>
          </Field>
          <Field
            v-if="!isClickedEditConfirm && (appStore.changesRefusal || editDialogErrorMessage)"
          >
            <FieldError>{{ appStore.changesRefusal || editDialogErrorMessage }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="isClickedEditConfirm"
          @click="isEditDialogOpen = false"
        >
          Cancel
        </Button>
        <Button size="sm" :disabled="readOnly" @click="handleUpdateApplication">
          <Spinner v-if="isClickedEditConfirm" class="animate-spin" />
          Save
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

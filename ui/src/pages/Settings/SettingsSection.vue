<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { toast } from 'vue-sonner'
import { Lock, OctagonX, Undo2 } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { FieldGroup, FieldLegend, FieldSet } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group'
import { Spinner } from '@/components/ui/spinner'
import ActionButton from '@/components/ActionButton.vue'
import PageShell from '@/components/PageShell.vue'
import CopyButton from '@/components/CopyButton.vue'
import CustomInput from '@/components/CustomInput.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import SettingField from './SettingField.vue'
import { watchFeed } from '@/lib/updates'
import {
  fetchSetting,
  testSetting,
  updateSetting,
  type Setting,
  type SettingSection,
  type SettingTestOutcome,
} from '@/services/api'
import { useAppStore } from '@/stores/app'

type SettingValues = Record<string, string>

interface FieldDefinition {
  key: string
  label: string
  description?: string
  error?: string
  placeholder?: string
  type?: string
  min?: number
  max?: number
  secret?: boolean
  checkOnSave?: boolean
  // Shown as-is and never loaded or saved; `value` is what it shows.
  readonly?: boolean
  value?: string
}

const props = withDefaults(
  defineProps<{
    title: string
    description: string
    section: SettingSection
    fields?: readonly FieldDefinition[]
    // More groups of fields below the first, each under its own title.
    subsections?: readonly {
      title: string
      description: string
      fields: readonly FieldDefinition[]
    }[]
    testLabel?: string
  }>(),
  {
    fields: () => [],
    subsections: () => [],
    testLabel: 'Test',
  }
)

// `actions` sits beside the status in the header (rare actions on the section's data, given the saved values),
// `status` above the fields,
// `links` at the foot's left (places elsewhere), `after` below the card.
defineSlots<{
  actions(props: { saved: SettingValues }): unknown
  status(): unknown
  links(): unknown
  after(): unknown
}>()

const appStore = useAppStore()
const status = computed(() => appStore.info?.settings?.[props.section])
const indicator = computed(() => appStore.sectionIndicator(props.section))

const groups = computed(() => [
  { title: '', description: '', fields: props.fields },
  ...props.subsections,
])
const keys = computed(() =>
  groups.value.flatMap(group =>
    group.fields.filter(field => !field.readonly).map(field => field.key)
  )
)
const editable = computed(() => keys.value.length > 0)

function fieldId(key: string) {
  return `${props.section}-${key.replace(/_/g, '-')}`
}

function valuesFrom(value: Setting['value']) {
  const result: SettingValues = {}
  keys.value.forEach(key => {
    const entry = value?.[key]
    result[key] = entry == null ? '' : String(entry)
  })
  return result
}

function errorMessage(err: unknown, fallback: string) {
  return err instanceof Error ? err.message : fallback
}

const values = ref<SettingValues>(valuesFrom(null))
const saved = ref<SettingValues>(valuesFrom(null))
const isLoading = ref(editable.value)
const loadError = ref<string | null>(null)
const saving = ref(false)
const requesting = ref(false)
const testing = computed(() => requesting.value || Boolean(status.value?.testing))
const error = ref('')
const dirty = computed(() =>
  keys.value.some(key => (values.value[key] ?? '').trim() !== (saved.value[key] ?? '').trim())
)
const readOnly = computed(() => saving.value || !!appStore.changesRefusal)
const saveReason = computed(
  () => appStore.changesRefusal || (dirty.value ? undefined : 'Nothing has changed.')
)

// Empty fields are sent as null.
const outgoingValue = computed(() => {
  const value: Record<string, string | null> = {}
  keys.value.forEach(key => {
    const trimmed = (values.value[key] ?? '').trim()
    value[key] = trimmed === '' ? null : trimmed
  })
  return value
})

function updateField(key: string, value: string | number | undefined) {
  values.value[key] = value == null ? '' : String(value)
  error.value = ''
}

async function load() {
  isLoading.value = true
  loadError.value = null
  error.value = ''
  try {
    const data = await fetchSetting(props.section)
    saved.value = valuesFrom(data.value)
    values.value = { ...saved.value }
  } catch (err) {
    loadError.value =
      (err instanceof Error && err.message) || `Failed to load ${props.title} settings`
  } finally {
    isLoading.value = false
  }
}

async function save() {
  if (readOnly.value || !dirty.value) return
  saving.value = true
  error.value = ''
  const before = appStore.infoVersion
  try {
    const data = await updateSetting(props.section, outgoingValue.value)
    saved.value = valuesFrom(data.value)
    values.value = { ...saved.value }
    toast.success(`${props.title} settings saved`)
    if (props.fields.some(field => field.checkOnSave !== false && saved.value[field.key]))
      appStore.setSettingApplying(props.section, before)
    await appStore.refresh()
  } catch (err) {
    error.value = errorMessage(err, `Failed to save ${props.title} settings`)
  } finally {
    saving.value = false
  }
}

async function test() {
  if (testing.value || appStore.changesRefusal) return
  requesting.value = true
  error.value = ''
  const before = appStore.infoVersion
  try {
    await testSetting(props.section, outgoingValue.value)
    appStore.setSettingTesting(props.section, before)
    await appStore.refresh()
  } catch (err) {
    error.value = errorMessage(err, `${props.title} test failed`)
  } finally {
    requesting.value = false
  }
}

function showOutcome(outcome: SettingTestOutcome) {
  if (outcome.ok) toast.success(outcome.message)
  else error.value = outcome.message
}

function reset() {
  values.value = { ...saved.value }
  error.value = ''
}

const leaveOpen = ref(false)
let leaveResolve: ((leave: boolean) => void) | null = null

onBeforeRouteLeave(() => {
  if (!dirty.value) return true
  leaveOpen.value = true
  return new Promise<boolean>(resolve => {
    leaveResolve = resolve
  })
})

function resolveLeave(leave: boolean) {
  leaveOpen.value = false
  leaveResolve?.(leave)
  leaveResolve = null
}

function onBeforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value) event.preventDefault()
}

let stopOutcomes: (() => void) | null = null

onMounted(() => {
  if (!editable.value) return
  load()
  window.addEventListener('beforeunload', onBeforeUnload)
  stopOutcomes = watchFeed<SettingTestOutcome>(
    `setting-tests:${props.section}`,
    async () => [],
    rows => rows.forEach(showOutcome)
  ).stop
})
onUnmounted(() => {
  window.removeEventListener('beforeunload', onBeforeUnload)
  stopOutcomes?.()
})
</script>

<template>
  <PageShell width="narrow">
    <div class="flex flex-col gap-6">
      <Card>
        <CardHeader>
          <CardTitle>{{ title }}</CardTitle>
          <CardDescription>{{ description }}</CardDescription>
          <CardAction v-if="indicator || $slots.actions" class="flex items-center gap-2">
            <StateIndicator v-if="indicator" v-bind="indicator" show-label />
            <slot name="actions" :saved="saved" />
          </CardAction>
        </CardHeader>

        <CardContent class="space-y-6">
          <p v-if="status?.message" class="text-sm text-muted-foreground">
            {{ status.message }}
          </p>
          <slot name="status" />

          <div v-if="isLoading" class="flex items-center gap-3 py-8 text-sm text-muted-foreground">
            <Spinner class="animate-spin" />
            Loading settings...
          </div>
          <Alert v-else-if="loadError" variant="destructive">
            <OctagonX />
            <AlertDescription>{{ loadError }}</AlertDescription>
          </Alert>
          <div v-else class="space-y-6 divide-y">
            <FieldSet v-for="group in groups" :key="group.title" class="min-w-0 not-last:pb-6">
              <FieldLegend v-if="group.title" class="mb-1 font-semibold">{{
                group.title
              }}</FieldLegend>
              <p v-if="group.description" class="text-sm text-muted-foreground">
                {{ group.description }}
              </p>
              <FieldGroup>
                <SettingField
                  v-for="field in group.fields"
                  :id="fieldId(field.key)"
                  :key="field.key"
                  :label="field.label"
                  :description="field.description"
                  :error="field.error ?? status?.channels?.[field.key]"
                >
                  <InputGroup v-if="field.readonly">
                    <InputGroupAddon><Lock /></InputGroupAddon>
                    <InputGroupInput :id="fieldId(field.key)" :model-value="field.value" readonly />
                    <InputGroupAddon v-if="field.value" align="inline-end">
                      <CopyButton place="input" :text="field.value" />
                    </InputGroupAddon>
                  </InputGroup>
                  <CustomInput
                    v-else-if="field.secret"
                    :id="fieldId(field.key)"
                    :readonly="readOnly"
                    secret
                    :model-value="values[field.key]"
                    :placeholder="field.placeholder"
                    @update:model-value="value => updateField(field.key, value)"
                  />
                  <Input
                    v-else
                    :id="fieldId(field.key)"
                    :readonly="readOnly"
                    :type="field.type"
                    :min="field.min"
                    :max="field.max"
                    :model-value="values[field.key]"
                    :placeholder="field.placeholder"
                    @update:model-value="value => updateField(field.key, value)"
                  />
                </SettingField>
              </FieldGroup>
            </FieldSet>
          </div>

          <Alert v-if="error" variant="destructive">
            <OctagonX />
            <AlertDescription>{{ error }}</AlertDescription>
          </Alert>
        </CardContent>

        <!-- Places elsewhere on the left; the form's own buttons on the right, saving last. -->
        <CardFooter
          v-if="(editable && !isLoading) || $slots.links"
          class="flex flex-wrap items-center gap-2"
        >
          <slot name="links" />
          <Button v-if="loadError" class="ml-auto max-sm:w-full" @click="load">Retry</Button>
          <div
            v-else-if="editable && !isLoading"
            class="ml-auto flex flex-col-reverse gap-2 max-sm:w-full sm:flex-row sm:flex-wrap sm:justify-end"
            data-form-actions
          >
            <Button v-if="dirty" variant="ghost" :disabled="readOnly" @click="reset()">
              <Undo2 />
              Reset
            </Button>
            <ActionButton
              variant="outline"
              size="default"
              :disabled="testing || !!appStore.changesRefusal"
              :reason="appStore.changesRefusal"
              @click="test()"
            >
              <Spinner v-if="testing" class="animate-spin" />
              {{ testLabel }}
            </ActionButton>
            <ActionButton
              size="default"
              :disabled="saving || !!saveReason"
              :reason="saveReason"
              @click="save()"
            >
              <Spinner v-if="saving" class="animate-spin" />
              Save changes
            </ActionButton>
          </div>
        </CardFooter>
      </Card>

      <slot name="after" />
    </div>

    <AlertDialog v-if="editable" :open="leaveOpen">
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Discard unsaved changes?</AlertDialogTitle>
          <AlertDialogDescription>
            Your changes to the {{ title }} settings haven't been saved.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel @click="resolveLeave(false)">Stay</AlertDialogCancel>
          <AlertDialogAction @click="resolveLeave(true)">Discard changes</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </PageShell>
</template>

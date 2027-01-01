<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Checkbox } from '@/components/ui/checkbox'
import { Button } from '@/components/ui/button'
import { Field, FieldGroup, FieldSet, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { useAppStore } from '@/stores/app'

// Asks before an action: opened by its `trigger` slot, or by `open` from a menu item.
const props = withDefaults(
  defineProps<{
    title: string
    body: string
    description?: string
    confirmText: string
    refusal?: string | null
    // The confirm button stays disabled until this is typed exactly.
    confirmPhrase?: string
    checkboxLabel?: string
    destructive?: boolean
    onConfirm: () => Promise<void>
  }>(),
  { destructive: false }
)

const open = defineModel<boolean>('open', { default: false })
const checked = defineModel<boolean>('checked', { default: false })
const appStore = useAppStore()

const typedPhrase = ref('')
const isClickedConfirm = ref(false)
const dialogErrorMessage = ref('')
const effectiveRefusal = computed(() => appStore.changesRefusal || props.refusal)
const confirmDisabled = computed(
  () =>
    isClickedConfirm.value ||
    !!effectiveRefusal.value ||
    (props.confirmPhrase !== undefined && typedPhrase.value !== props.confirmPhrase)
)

watch(open, shown => {
  checked.value = false
  if (!shown) return
  isClickedConfirm.value = false
  dialogErrorMessage.value = ''
  typedPhrase.value = ''
})

watch(
  () => props.checkboxLabel,
  () => {
    checked.value = false
  }
)

async function onClickConfirm() {
  if (confirmDisabled.value) return
  dialogErrorMessage.value = ''
  isClickedConfirm.value = true
  try {
    await props.onConfirm()
    open.value = false
  } catch (err) {
    dialogErrorMessage.value = err instanceof Error ? err.message : `${props.confirmText} failed`
  } finally {
    isClickedConfirm.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogTrigger v-if="$slots.trigger" as-child>
      <slot name="trigger" />
    </DialogTrigger>
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>{{ props.title }}</DialogTitle>
        <DialogDescription v-if="props.description">
          {{ props.description }}
        </DialogDescription>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field>
            <p class="text-sm text-muted-foreground">{{ props.body }}</p>
            <slot />
          </Field>
          <Field v-if="props.checkboxLabel" orientation="horizontal">
            <FieldLabel>
              <Checkbox
                v-model="checked"
                :disabled="isClickedConfirm || !!appStore.changesRefusal"
              />
              {{ props.checkboxLabel }}
            </FieldLabel>
          </Field>
          <Field v-if="props.confirmPhrase">
            <FieldLabel for="confirm-phrase"
              >Type “{{ props.confirmPhrase }}” to confirm</FieldLabel
            >
            <Input
              id="confirm-phrase"
              v-model="typedPhrase"
              :disabled="isClickedConfirm || !!appStore.changesRefusal"
              autocomplete="off"
            />
          </Field>
          <Field v-if="!isClickedConfirm && (effectiveRefusal || dialogErrorMessage)">
            <FieldError>{{ effectiveRefusal || dialogErrorMessage }}</FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button size="sm" variant="outline" :disabled="isClickedConfirm" @click="open = false">
          Cancel
        </Button>
        <Button
          size="sm"
          :variant="props.destructive ? 'destructive' : 'default'"
          :disabled="confirmDisabled"
          @click="onClickConfirm"
        >
          <Spinner v-if="isClickedConfirm" class="animate-spin" />
          {{ props.confirmText }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

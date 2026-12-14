<script setup lang="ts">
import { ref, watch } from 'vue'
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
import { Field, FieldGroup, FieldSet, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'

// Asks before an action: opened by its `trigger` slot, or by `open` from a menu item.
const props = withDefaults(
  defineProps<{
    title: string
    body: string
    description?: string
    confirmText: string
    // The confirm button stays disabled until this is typed exactly.
    confirmPhrase?: string
    destructive?: boolean
    onConfirm: () => Promise<void>
  }>(),
  { destructive: false }
)

const open = defineModel<boolean>('open', { default: false })

const typedPhrase = ref('')
const isClickedConfirm = ref(false)
const dialogErrorMessage = ref('')

watch(open, shown => {
  if (!shown) return
  isClickedConfirm.value = false
  dialogErrorMessage.value = ''
  typedPhrase.value = ''
})

async function onClickConfirm() {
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
          </Field>
          <Field v-if="props.confirmPhrase">
            <FieldLabel for="confirm-phrase"
              >Type “{{ props.confirmPhrase }}” to confirm</FieldLabel
            >
            <Input id="confirm-phrase" v-model="typedPhrase" autocomplete="off" />
          </Field>
          <Field v-if="dialogErrorMessage">
            <FieldError>{{ dialogErrorMessage }}</FieldError>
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
          :disabled="
            isClickedConfirm ||
            (props.confirmPhrase !== undefined && typedPhrase !== props.confirmPhrase)
          "
          @click="onClickConfirm"
        >
          <Spinner v-if="isClickedConfirm" class="animate-spin" />
          {{ props.confirmText }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

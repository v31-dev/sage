<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Button, type ButtonVariants } from '@/components/ui/button'
import { Field, FieldGroup, FieldSet, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import IconButton from '@/components/IconButton.vue'
import { type LucideIcon } from 'lucide-vue-next'

interface Props {
  triggerText: string
  title: string
  body: string
  description?: string
  confirmText?: string
  // The confirm button stays disabled until this is typed exactly.
  confirmPhrase?: string
  destructive?: boolean
  // The trigger's own look, in place of the one `destructive` gives it.
  triggerVariant?: ButtonVariants['variant']
  icon?: LucideIcon
  // Shows only the icon, with `triggerText` as its name and tooltip.
  iconOnly?: boolean
  disabled?: boolean
  loading?: boolean
  triggerClass?: string
  onConfirm: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {
  destructive: false,
  iconOnly: false,
  disabled: false,
  loading: false,
})

const confirmLabel = computed(() => props.confirmText ?? props.triggerText)

const isDialogOpen = ref(false)
const typedPhrase = ref('')
const isClickedConfirm = ref(false)
const dialogErrorMessage = ref('')

function openDialog() {
  isDialogOpen.value = true
  isClickedConfirm.value = false
  dialogErrorMessage.value = ''
  typedPhrase.value = ''
}

async function onClickConfirm() {
  isClickedConfirm.value = true

  await new Promise(resolve => setTimeout(resolve, 1000))

  try {
    await props.onConfirm()
    isDialogOpen.value = false
  } catch (err) {
    dialogErrorMessage.value = err instanceof Error ? err.message : `${confirmLabel.value} failed`
  } finally {
    isClickedConfirm.value = false
  }
}
</script>

<template>
  <Dialog v-model:open="isDialogOpen">
    <DialogTrigger v-if="iconOnly && icon" asChild>
      <IconButton
        :icon="icon"
        :label="triggerText"
        :destructive="destructive"
        :disabled="disabled"
        :loading="loading"
        :class="triggerClass"
        @click="openDialog"
      />
    </DialogTrigger>
    <DialogTrigger v-else asChild>
      <Button
        @click="openDialog"
        :variant="triggerVariant ?? (destructive ? 'destructive' : 'outline')"
        size="sm"
        :disabled="disabled"
        :class="triggerClass"
      >
        <Spinner class="animate-spin" v-if="loading" />
        <component :is="icon" v-if="icon" />{{ triggerText }}
      </Button>
    </DialogTrigger>
    <DialogContent class="sm:max-w-[600px]">
      <DialogHeader>
        <DialogTitle>{{ title }}</DialogTitle>
        <DialogDescription v-if="description">
          {{ description }}
        </DialogDescription>
      </DialogHeader>
      <FieldSet>
        <FieldGroup>
          <Field>
            <p class="text-sm text-muted-foreground">{{ body }}</p>
          </Field>
          <Field v-if="confirmPhrase">
            <FieldLabel for="confirm-phrase">Type {{ confirmPhrase }} to confirm</FieldLabel>
            <Input id="confirm-phrase" v-model="typedPhrase" autocomplete="off" />
          </Field>
          <Field>
            <FieldError v-if="dialogErrorMessage">{{ dialogErrorMessage }} </FieldError>
          </Field>
        </FieldGroup>
      </FieldSet>
      <DialogFooter>
        <Button
          size="sm"
          :variant="destructive ? 'destructive' : 'default'"
          @click="onClickConfirm"
          :disabled="
            isClickedConfirm || (confirmPhrase !== undefined && typedPhrase !== confirmPhrase)
          "
        >
          <Spinner class="animate-spin" v-if="isClickedConfirm" />
          {{ confirmLabel }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

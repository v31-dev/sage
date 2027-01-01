<script setup lang="ts">
import { computed } from 'vue'
import { type ButtonVariants } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import ActionButton from '@/components/ActionButton.vue'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import IconButton from '@/components/IconButton.vue'
import { type LucideIcon } from '@lucide/vue'
import { useAppStore } from '@/stores/app'

interface Props {
  triggerText: string
  title: string
  body: string
  description?: string
  confirmText?: string
  // The confirm button stays disabled until this is typed exactly.
  confirmPhrase?: string
  checkboxLabel?: string
  destructive?: boolean
  // The trigger's own look, in place of the one `destructive` gives it.
  triggerVariant?: ButtonVariants['variant']
  icon?: LucideIcon
  // Shows only the icon, with `triggerText` as its name and tooltip.
  iconOnly?: boolean
  disabled?: boolean
  // Why it is disabled, in the trigger's tooltip.
  disabledReason?: string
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

const checked = defineModel<boolean>('checked', { default: false })
const appStore = useAppStore()
const confirmLabel = computed(() => props.confirmText ?? props.triggerText)
const effectiveDisabled = computed(() => props.disabled || !!appStore.changesRefusal)
const effectiveReason = computed(
  () => appStore.changesRefusal ?? (props.disabled ? props.disabledReason : undefined)
)
</script>

<template>
  <ConfirmationDialog
    v-model:checked="checked"
    :title="title"
    :body="body"
    :description="description"
    :confirm-text="confirmLabel"
    :refusal="effectiveDisabled ? effectiveReason || 'This action is unavailable.' : undefined"
    :confirm-phrase="confirmPhrase"
    :checkbox-label="checkboxLabel"
    :destructive="destructive"
    :on-confirm="onConfirm"
  >
    <slot />
    <template #trigger>
      <IconButton
        v-if="iconOnly && icon"
        :icon="icon"
        :label="triggerText"
        :destructive="destructive"
        :disabled="effectiveDisabled"
        :loading="loading"
        :tooltip="effectiveDisabled ? effectiveReason : undefined"
        :class="triggerClass"
      />
      <ActionButton
        v-else
        :variant="triggerVariant ?? (destructive ? 'destructive' : 'outline')"
        :disabled="effectiveDisabled"
        :reason="effectiveDisabled ? effectiveReason : undefined"
        :class="triggerClass"
      >
        <Spinner v-if="loading" class="animate-spin" />
        <component :is="icon" v-if="icon" />{{ triggerText }}
      </ActionButton>
    </template>
  </ConfirmationDialog>
</template>

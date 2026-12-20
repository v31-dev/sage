<script setup lang="ts">
import { computed } from 'vue'
import { type ButtonVariants } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import ActionButton from '@/components/ActionButton.vue'
import ConfirmationDialog from '@/components/ConfirmationDialog.vue'
import IconButton from '@/components/IconButton.vue'
import { type LucideIcon } from '@lucide/vue'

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

const confirmLabel = computed(() => props.confirmText ?? props.triggerText)
</script>

<template>
  <ConfirmationDialog
    :title="title"
    :body="body"
    :description="description"
    :confirm-text="confirmLabel"
    :refusal="disabled ? disabledReason || 'This action is unavailable.' : undefined"
    :confirm-phrase="confirmPhrase"
    :destructive="destructive"
    :on-confirm="onConfirm"
  >
    <template #trigger>
      <IconButton
        v-if="iconOnly && icon"
        :icon="icon"
        :label="triggerText"
        :destructive="destructive"
        :disabled="disabled"
        :loading="loading"
        :tooltip="disabled ? disabledReason : undefined"
        :class="triggerClass"
      />
      <ActionButton
        v-else
        :variant="triggerVariant ?? (destructive ? 'destructive' : 'outline')"
        :disabled="disabled"
        :reason="disabled ? disabledReason : undefined"
        :class="triggerClass"
      >
        <Spinner v-if="loading" class="animate-spin" />
        <component :is="icon" v-if="icon" />{{ triggerText }}
      </ActionButton>
    </template>
  </ConfirmationDialog>
</template>

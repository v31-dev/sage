<script setup lang="ts">
import { computed, useAttrs } from 'vue'
import { Button, type ButtonVariants } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'

// A labelled action whose `reason` (why it is disabled) shows in a tooltip. The tooltip hangs on a wrapper that
// takes the layout classes and, while there is a reason, keyboard focus, so a disabled button still tells why; every
// other attribute, such as a wrapping trigger's click, goes to the button itself.
defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    variant?: ButtonVariants['variant']
    size?: ButtonVariants['size']
    disabled?: boolean
    reason?: string
  }>(),
  { size: 'sm' }
)

const attrs = useAttrs()
const buttonAttrs = computed(() => {
  const { class: _layout, ...rest } = attrs
  return rest
})
</script>

<template>
  <TooltipProvider v-if="props.reason">
    <Tooltip>
      <TooltipTrigger as-child>
        <span tabindex="0" class="inline-flex" :class="attrs.class" data-action-reason>
          <Button
            v-bind="buttonAttrs"
            :size="props.size"
            class="w-full"
            :variant="props.variant"
            :disabled="props.disabled"
          >
            <slot />
          </Button>
        </span>
      </TooltipTrigger>
      <TooltipContent>{{ props.reason }}</TooltipContent>
    </Tooltip>
  </TooltipProvider>
  <span v-else class="inline-flex" :class="attrs.class">
    <Button
      v-bind="buttonAttrs"
      :size="props.size"
      class="w-full"
      :variant="props.variant"
      :disabled="props.disabled"
    >
      <slot />
    </Button>
  </span>
</template>

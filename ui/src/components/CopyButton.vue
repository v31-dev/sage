<script setup lang="ts">
import { computed } from 'vue'
import { useClipboard } from '@vueuse/core'
import { Check, Copy } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { InputGroupButton } from '@/components/ui/input-group'

// `place` is where it sits: beside a `text`, as large as the font it inherits; in an `input` group; or, left out, on
// its own.
const props = defineProps<{ text: string; place?: 'text' | 'input' }>()

// Shows a check for two seconds after copying. Needs a secure context (https), which Sage
// is always served over; without clipboard support the button is left out.
const { copy, copied, isSupported } = useClipboard({ copiedDuring: 2000 })

// Beside a text, what can be clicked reaches past the icon, which alone would be hard to tap.
const TEXT_CLASS =
  'relative size-[1em] rounded-sm text-[length:inherit] text-muted-foreground after:absolute after:-inset-1.5 hover:bg-transparent hover:text-foreground dark:hover:bg-transparent'

const look = computed(() =>
  props.place === 'text'
    ? { button: Button, size: 'icon-sm' as const, class: TEXT_CLASS, icon: 'size-[1em]' }
    : props.place === 'input'
      ? { button: InputGroupButton, size: 'icon-xs' as const }
      : { button: Button, size: 'icon-sm' as const }
)
</script>

<template>
  <component
    :is="look.button"
    v-if="isSupported"
    :size="look.size"
    :class="look.class"
    type="button"
    variant="ghost"
    :aria-label="copied ? 'Copied' : 'Copy to clipboard'"
    @click="copy(props.text)"
  >
    <Check v-if="copied" :class="look.icon" />
    <Copy v-else :class="look.icon" />
  </component>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Progress } from '@/components/ui/progress'
import { TONES } from '@/lib/tone'

interface Props {
  value: number
  // Without its percentage above it, for a row that gives its own reading.
  bare?: boolean
}

const props = withDefaults(defineProps<Props>(), { bare: false })

// The label keeps the raw reading; the bar needs a usable 0-100 track position
const barValue = computed(() =>
  Number.isFinite(props.value) ? Math.min(Math.max(props.value, 0), 100) : 0
)

function getStatusColor(percent: number) {
  if (percent < 50) return TONES.success.bar
  if (percent < 70) return TONES.warning.bar
  return TONES.error.bar
}

function getStatusTextColor(percent: number) {
  if (percent < 50) return TONES.success.text
  if (percent < 70) return TONES.warning.text
  return TONES.error.text
}
</script>

<template>
  <div v-if="!props.bare" class="flex justify-between items-center mb-1">
    <span class="text-xs font-semibold" :class="getStatusTextColor(props.value)">
      {{ Math.round(props.value * 10) / 10 }}%
    </span>
  </div>
  <Progress class="h-1.5 bg-muted" :class="getStatusColor(props.value)" :model-value="barValue" />
</template>

<script setup lang="ts">
import { Card, CardAction, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import type { MetricsPeriod } from '@/services/api'

// What a metrics page shows and the period its charts cover.
const props = defineProps<{ title: string; description?: string }>()
const period = defineModel<MetricsPeriod>('period', { required: true })

const PERIODS: MetricsPeriod[] = ['1h', '24h', '1w']

// Clicking the chosen period again would clear it; the charts always cover one.
function choose(value: unknown) {
  if (typeof value === 'string' && value) period.value = value as MetricsPeriod
}
</script>

<template>
  <Card>
    <CardHeader>
      <CardTitle class="text-lg">{{ props.title }}</CardTitle>
      <CardDescription v-if="props.description" data-metrics-description>
        {{ props.description }}
      </CardDescription>
      <CardAction>
        <ToggleGroup
          type="single"
          variant="outline"
          size="sm"
          aria-label="Period"
          :model-value="period"
          @update:model-value="choose"
        >
          <ToggleGroupItem v-for="p in PERIODS" :key="p" :value="p" class="px-3" data-period>
            {{ p }}
          </ToggleGroupItem>
        </ToggleGroup>
      </CardAction>
    </CardHeader>
  </Card>
</template>

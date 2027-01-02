<script setup lang="ts">
import type { ChartConfig } from '@/components/ui/chart'
import { VisArea, VisLine, VisPlotline, VisStackedBar, VisAxis, VisXYContainer } from '@unovis/vue'
import { CurveType, PlotlineLabelPosition, PlotlineLineStylePresets } from '@unovis/ts'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  ChartContainer,
  ChartCrosshair,
  ChartTooltip,
  ChartTooltipContent,
  componentToString,
} from '@/components/ui/chart'
import { computed } from 'vue'
import { axisLabel, countTicks } from '@/lib/metrics'
import { CHART_COLORS } from '@/lib/tone'
import { formatDate, formatTime } from '@/lib/utils'

interface Series {
  key: string
  name: string
  tooltip_label: string
  color: string
  opacity?: number
}

interface ChartDataPoint {
  date: Date
  [key: string]: number | Date | string | null
}

interface Props {
  title: string
  data: ChartDataPoint[]
  series: Series[]
  unit: string
  yMax?: number
  height?: string
  type?: 'area' | 'line' | 'bar'
  // Dashed lines across the chart at fixed values.
  limits?: { value: number; label: string }[]
}

const props = withDefaults(defineProps<Props>(), {
  height: '300px',
  type: 'area',
  limits: () => [],
})

const chartConfig = computed(() => {
  const config: ChartConfig = {}
  for (const s of props.series) {
    config[s.tooltip_label] = {
      label: s.name,
      color: s.color,
    }
  }
  return config
})

const barAccessors = computed(() =>
  props.series.map(s => (d: ChartDataPoint) => (d[s.key] as number | null) ?? 0)
)

const barColors = computed(() => props.series.map(s => s.color))

const yAccessors = computed(() => props.series.map(s => (d: ChartDataPoint) => d[s.key] as number))

// Bars count things, so their axis gets whole-number ticks up to yMax.
const yTickValues = computed(() =>
  props.type === 'bar' && props.yMax ? countTicks(props.yMax) : undefined
)

const tooltipTime = (d: number | Date) => formatDate(d instanceof Date ? d : new Date(d))
const yAxisLabel = (d: number) => axisLabel(d, props.unit)

function tooltipColor(_: unknown, i: number) {
  return props.series[i]?.color
}
</script>

<template>
  <Card>
    <CardHeader class="pb-2">
      <CardTitle class="text-lg font-semibold">{{ title }}</CardTitle>
    </CardHeader>
    <CardContent :style="{ height }">
      <ChartContainer :config="chartConfig">
        <VisXYContainer :data="data" :margin="{ top: 10, bottom: 10 }" :yDomain="[0, props.yMax]">
          <VisStackedBar
            v-if="props.type == 'bar'"
            :x="(d: ChartDataPoint) => d.date"
            :y="barAccessors"
            :color="barColors"
            :barPadding="0.25"
            :roundedCorners="2"
            :barMinHeight1Px="true"
            :barMinHeightZeroValue="0"
          />

          <template v-for="s in props.series" :key="s.key">
            <VisArea
              v-if="props.type == 'area'"
              :x="(d: ChartDataPoint) => d.date"
              :y="(d: ChartDataPoint) => d[s.key]"
              :color="s.color"
              :opacity="s.opacity ?? 0.4"
              :line="true"
              :lineColor="s.color"
              :lineWidth="1"
              :curveType="CurveType.StepAfter"
              :fallbackValue="undefined"
              :interpolateMissingData="false"
            />

            <VisLine
              v-if="props.type == 'line'"
              :x="(d: ChartDataPoint) => d.date"
              :y="(d: ChartDataPoint) => d[s.key] ?? undefined"
              :color="s.color"
              :fallbackValue="undefined"
              :interpolateMissingData="false"
            />
          </template>

          <VisPlotline
            v-for="limit in props.limits"
            :key="limit.value"
            :value="limit.value"
            :labelText="limit.label"
            :labelPosition="PlotlineLabelPosition.TopLeft"
            :lineStyle="PlotlineLineStylePresets.Dash"
            :lineWidth="1"
            :color="CHART_COLORS.limit"
            labelColor="var(--muted-foreground)"
          />

          <VisAxis
            type="x"
            :x="(d: ChartDataPoint) => d.date"
            :num-ticks="5"
            :tick-format="formatTime"
          />

          <VisAxis type="y" :num-ticks="3" :tick-values="yTickValues" :tick-format="yAxisLabel" />

          <ChartTooltip />
          <ChartCrosshair
            :x="(d: ChartDataPoint) => d.date.getTime()"
            :y="props.type === 'bar' ? undefined : yAccessors"
            :yStacked="props.type === 'bar' ? yAccessors : undefined"
            :template="
              componentToString(chartConfig, ChartTooltipContent, {
                labelFormatter: tooltipTime,
              })
            "
            :color="tooltipColor"
          />
        </VisXYContainer>
      </ChartContainer>
    </CardContent>
  </Card>
</template>

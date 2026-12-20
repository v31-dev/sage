<script lang="ts">
import type { BackupSchedule } from '@/services/api'

const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const KINDS = [
  { value: 'none', label: 'None' },
  { value: 'hours', label: 'Every few hours' },
  { value: 'day', label: 'Daily' },
  { value: 'week', label: 'Weekly' },
  { value: 'month', label: 'Monthly' },
]
const INTERVALS = [1, 2, 3, 4, 6, 8, 12]
const DAYS = Array.from({ length: 28 }, (_, index) => index + 1)

const pad = (value: number) => String(value).padStart(2, '0')
const clock = (minutes: number) =>
  `${pad(Math.floor(minutes / 60) % 12 || 12)}:${pad(minutes % 60)} ${minutes < 720 ? 'AM' : 'PM'}`

export function describeBackupSchedule(schedule: BackupSchedule | null): string {
  if (!schedule) return 'Not scheduled'
  if (schedule.every === 'hours') {
    const every = schedule.interval === 1 ? 'Every hour' : `Every ${schedule.interval} hours`
    return `${every} at :${pad(schedule.minute)} UTC`
  }
  const time = clock(schedule.hour * 60 + schedule.minute)
  if (schedule.every === 'day') return `Daily at ${time} UTC`
  if (schedule.every === 'week') return `Weekly on ${WEEKDAYS[schedule.weekday - 1]} at ${time} UTC`
  return `Monthly on day ${schedule.day} at ${time} UTC`
}

// When the schedule runs in the browser's time zone, at its offset today; null without a schedule or in a browser
// on UTC.
export function localBackupSchedule(schedule: BackupSchedule | null): string | null {
  const offset = -new Date().getTimezoneOffset()
  if (!schedule || offset === 0) return null
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
  if (schedule.every === 'hours') {
    return `at :${pad((((schedule.minute + offset) % 60) + 60) % 60)} past the hour, your time (${zone})`
  }
  const minutes = schedule.hour * 60 + schedule.minute + offset
  const shift = Math.floor(minutes / 1440)
  const local = minutes - shift * 1440
  const time = clock(local)
  if (schedule.every === 'week') {
    return `${WEEKDAYS[(schedule.weekday - 1 + shift + 7) % 7]} ${time} your time (${zone})`
  }
  if (schedule.every === 'month' && shift) {
    return `${shift < 0 ? 'the day before' : 'the next day'} at ${time} your time (${zone})`
  }
  return `${time} your time (${zone})`
}
</script>

<script setup lang="ts">
import { computed } from 'vue'
import { Input } from '@/components/ui/input'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

const props = defineProps<{ id: string; disabled?: boolean }>()
const schedule = defineModel<BackupSchedule | null>({ required: true })

const kind = computed({
  get: () => schedule.value?.every ?? 'none',
  set: (every: string) => {
    const current = schedule.value
    const time =
      current && 'hour' in current
        ? { hour: current.hour, minute: current.minute }
        : { hour: 0, minute: 0 }
    if (every === 'none') schedule.value = null
    else if (every === 'hours') schedule.value = { every: 'hours', interval: 1, minute: 0 }
    else if (every === 'day') schedule.value = { every: 'day', ...time }
    else if (every === 'week') schedule.value = { every: 'week', weekday: 1, ...time }
    else schedule.value = { every: 'month', day: 1, ...time }
  },
})

function change(fields: Record<string, number>) {
  schedule.value = { ...schedule.value!, ...fields } as BackupSchedule
}

const time = computed({
  get: () =>
    schedule.value && 'hour' in schedule.value
      ? `${pad(schedule.value.hour)}:${pad(schedule.value.minute)}`
      : '',
  set: (value: string) => {
    const [hour, minute] = value.split(':').map(Number)
    if (value) change({ hour: hour!, minute: minute! })
  },
})

const local = computed(() => localBackupSchedule(schedule.value))
</script>

<template>
  <Field>
    <FieldLabel :for="`${props.id}-repeat`"> Backup Schedule (optional) </FieldLabel>
    <Select v-model="kind" :disabled="props.disabled">
      <SelectTrigger :id="`${props.id}-repeat`">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem v-for="option in KINDS" :key="option.value" :value="option.value">
          {{ option.label }}
        </SelectItem>
      </SelectContent>
    </Select>
  </Field>
  <div v-if="schedule" class="grid grid-cols-2 gap-3">
    <template v-if="schedule.every === 'hours'">
      <Field>
        <FieldLabel :for="`${props.id}-interval`"> Every </FieldLabel>
        <Select
          :model-value="String(schedule.interval)"
          :disabled="props.disabled"
          @update:model-value="value => change({ interval: Number(value) })"
        >
          <SelectTrigger :id="`${props.id}-interval`">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem v-for="hours in INTERVALS" :key="hours" :value="String(hours)">
              {{ hours === 1 ? '1 hour' : `${hours} hours` }}
            </SelectItem>
          </SelectContent>
        </Select>
      </Field>
      <Field>
        <FieldLabel :for="`${props.id}-minute`"> Minute </FieldLabel>
        <Input
          :id="`${props.id}-minute`"
          type="number"
          min="0"
          max="59"
          :model-value="schedule.minute"
          @update:model-value="value => change({ minute: Number(value) })"
        />
      </Field>
    </template>
    <template v-else>
      <Field v-if="schedule.every === 'week'">
        <FieldLabel :for="`${props.id}-weekday`"> Day </FieldLabel>
        <Select
          :model-value="String(schedule.weekday)"
          :disabled="props.disabled"
          @update:model-value="value => change({ weekday: Number(value) })"
        >
          <SelectTrigger :id="`${props.id}-weekday`">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem v-for="(name, index) in WEEKDAYS" :key="name" :value="String(index + 1)">
              {{ name }}
            </SelectItem>
          </SelectContent>
        </Select>
      </Field>
      <Field v-if="schedule.every === 'month'">
        <FieldLabel :for="`${props.id}-day`"> Day of the month </FieldLabel>
        <Select
          :model-value="String(schedule.day)"
          :disabled="props.disabled"
          @update:model-value="value => change({ day: Number(value) })"
        >
          <SelectTrigger :id="`${props.id}-day`">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem v-for="day in DAYS" :key="day" :value="String(day)">{{ day }}</SelectItem>
          </SelectContent>
        </Select>
      </Field>
      <Field :class="schedule.every === 'day' && 'col-span-2'">
        <FieldLabel :for="`${props.id}-time`"> Time (UTC) </FieldLabel>
        <Input :id="`${props.id}-time`" v-model="time" type="time" />
      </Field>
    </template>
  </div>
  <FieldDescription v-if="local">{{ local }}</FieldDescription>
</template>

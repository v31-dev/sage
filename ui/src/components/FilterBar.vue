<script lang="ts">
// A list's filter: a dropdown of choices, with one for any, or a field.
export interface FilterDropdown {
  key: string
  label: string
  any: string
  options: string[]
}

export interface FilterField {
  key: string
  label: string
  type: 'text' | 'datetime-local'
  placeholder?: string
}
</script>

<script setup lang="ts" generic="Filters extends Record<string, string>">
import { computed } from 'vue'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

// The filters of a list, by key, '' for none. A dropdown applies when chosen, a field once it is committed (Enter, or
// leaving it), not at each key. `id` names the controls: `<id>-<key>`.
const props = defineProps<{ id: string; dropdowns?: FilterDropdown[]; fields?: FilterField[] }>()
const filters = defineModel<Filters>({ required: true })

// A dropdown's choice for no filter, since a select item cannot have an empty value.
const ANY = 'any'

// An odd last dropdown takes the whole row where nothing pairs with it: on a phone a field takes its own row, and
// without fields nothing follows it until four columns from `xl`.
const loneDropdownSpan = computed(() =>
  props.fields?.length ? 'max-sm:col-span-2' : 'col-span-2 xl:col-span-1'
)

// A new value only: committing a field again (Enter, then leaving it) changes nothing.
function set(key: string, value: string) {
  if (filters.value[key] === value) return
  filters.value = { ...filters.value, [key]: value } as Filters
}
</script>

<template>
  <div class="grid gap-3 grid-cols-2 xl:grid-cols-4">
    <div
      v-for="(dropdown, index) in props.dropdowns"
      :key="dropdown.key"
      :class="[
        'space-y-1',
        index === props.dropdowns!.length - 1 && index % 2 === 0 && loneDropdownSpan,
      ]"
    >
      <Label :for="`${props.id}-${dropdown.key}`" class="text-xs">{{ dropdown.label }}</Label>
      <Select
        :model-value="filters[dropdown.key] || ANY"
        @update:model-value="value => set(dropdown.key, value === ANY ? '' : String(value))"
      >
        <SelectTrigger :id="`${props.id}-${dropdown.key}`" class="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem :value="ANY">{{ dropdown.any }}</SelectItem>
          <SelectItem v-for="option in dropdown.options" :key="option" :value="option">
            {{ option }}
          </SelectItem>
        </SelectContent>
      </Select>
    </div>
    <div v-for="field in props.fields" :key="field.key" class="col-span-2 space-y-1 sm:col-span-1">
      <Label :for="`${props.id}-${field.key}`" class="text-xs">{{ field.label }}</Label>
      <Input
        :id="`${props.id}-${field.key}`"
        :type="field.type"
        :placeholder="field.placeholder"
        :model-value="filters[field.key]"
        @change="set(field.key, ($event.target as HTMLInputElement).value.trim())"
      />
    </div>
  </div>
</template>

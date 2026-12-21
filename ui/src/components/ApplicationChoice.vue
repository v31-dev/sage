<script setup lang="ts">
import { Checkbox } from '@/components/ui/checkbox'
import { Field, FieldGroup, FieldLabel, FieldLegend, FieldSet } from '@/components/ui/field'

// A project's applications as checkboxes; `chosen` holds the names of those checked.
const props = defineProps<{
  id: string
  applications: { name: string; label: string }[]
  disabled?: boolean
}>()
const chosen = defineModel<string[]>({ required: true })

function toggle(name: string, checked: boolean | 'indeterminate') {
  chosen.value =
    checked === true
      ? [...chosen.value, name]
      : chosen.value.filter(chosenName => chosenName !== name)
}
</script>

<template>
  <FieldSet>
    <FieldLegend variant="label">Applications</FieldLegend>
    <FieldGroup class="gap-3">
      <Field
        v-for="application in props.applications"
        :key="application.name"
        orientation="horizontal"
      >
        <Checkbox
          :id="`${props.id}-${application.name}`"
          :model-value="chosen.includes(application.name)"
          :disabled="props.disabled"
          @update:model-value="toggle(application.name, $event)"
        />
        <FieldLabel :for="`${props.id}-${application.name}`" class="font-normal">
          {{ application.label }}
        </FieldLabel>
      </Field>
    </FieldGroup>
  </FieldSet>
</template>

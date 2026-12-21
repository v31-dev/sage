<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { FieldError } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { ItemFooter } from '@/components/ui/item'
import { Label } from '@/components/ui/label'
import { Spinner } from '@/components/ui/spinner'
import { BACKUP_NOTE_MAX_LENGTH } from '@/services/api'
import { useAppStore } from '@/stores/app'

const props = defineProps<{
  note: string | null
  save: (note: string | null) => Promise<void>
}>()

const emit = defineEmits<{ close: [] }>()

const appStore = useAppStore()
const draft = ref(props.note ?? '')
const isSaving = ref(false)
const readOnly = computed(() => isSaving.value || !!appStore.changesRefusal)

async function onSubmit() {
  if (readOnly.value) return
  isSaving.value = true
  try {
    const cleaned = draft.value.trim() || null
    await props.save(cleaned)
    toast.success(cleaned ? 'Saving backup note' : 'Clearing backup note')
    emit('close')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to save backup note')
  } finally {
    isSaving.value = false
  }
}
</script>

<template>
  <ItemFooter class="basis-full flex-col items-stretch gap-3" data-note-editor>
    <form class="flex flex-col gap-3" @submit.prevent="onSubmit">
      <div class="space-y-2">
        <Label>Note (optional)</Label>
        <Input
          v-model="draft"
          :maxlength="BACKUP_NOTE_MAX_LENGTH"
          :disabled="readOnly"
          placeholder="e.g. Before upgrading to v0.3"
          autofocus
        />
      </div>
      <FieldError v-if="!isSaving && appStore.changesRefusal">
        {{ appStore.changesRefusal }}
      </FieldError>
      <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button
          size="sm"
          type="button"
          variant="outline"
          :disabled="isSaving"
          @click="emit('close')"
        >
          Cancel
        </Button>
        <Button size="sm" type="submit" :disabled="readOnly">
          <Spinner v-if="isSaving" class="animate-spin" />
          Save
        </Button>
      </div>
    </form>
  </ItemFooter>
</template>

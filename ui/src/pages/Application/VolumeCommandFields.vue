<script setup lang="ts">
import { Field } from '@/components/ui/field'
import { Textarea } from '@/components/ui/textarea'
import FieldLabelHelp from '@/components/FieldLabelHelp.vue'

// The volume's backup and restore commands, blank for none.
const props = defineProps<{ id: string }>()
const backupCommand = defineModel<string>('backupCommand', { required: true })
const restoreCommand = defineModel<string>('restoreCommand', { required: true })

const backupHelp =
  "Runs in the running container before each backup of this volume, which then never stops it. It should write into this volume's path."
const restoreHelp =
  "Runs in the running container after a restore puts this volume's files back. It needs a backup command."
</script>

<template>
  <Field>
    <FieldLabelHelp :for="`${props.id}-backup-command`" :help="backupHelp">
      Backup Command (optional)
    </FieldLabelHelp>
    <Textarea
      :id="`${props.id}-backup-command`"
      v-model="backupCommand"
      class="resize-none font-mono text-xs"
      placeholder='e.g. pg_dump -U "$POSTGRES_USER" -f /dump/db.sql "$POSTGRES_DB"'
    />
  </Field>
  <Field>
    <FieldLabelHelp :for="`${props.id}-restore-command`" :help="restoreHelp">
      Restore Command (optional)
    </FieldLabelHelp>
    <Textarea
      :id="`${props.id}-restore-command`"
      v-model="restoreCommand"
      class="resize-none font-mono text-xs"
      placeholder='e.g. psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /dump/db.sql'
    />
  </Field>
</template>

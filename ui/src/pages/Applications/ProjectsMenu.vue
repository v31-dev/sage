<script setup lang="ts">
import { ref } from 'vue'
import { Ellipsis, Upload, Variable } from '@lucide/vue'
import { toast } from 'vue-sonner'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import IconButton from '@/components/IconButton.vue'
import GlobalEnvDialog from './GlobalEnvDialog.vue'
import ImportDialog from './ImportDialog.vue'
import { importProject } from '@/services/api'

const emit = defineEmits<{
  changed: []
}>()

const importOpen = ref(false)
const globalEnvOpen = ref(false)

async function onImport(fields: { label: string; file: unknown }) {
  await importProject(fields)
  toast.success('Project imported')
  emit('changed')
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem @select="importOpen = true"><Upload />Import project</DropdownMenuItem>
      <DropdownMenuItem @select="globalEnvOpen = true">
        <Variable />Global environment
      </DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  <ImportDialog
    v-model:open="importOpen"
    title="Import Project"
    kind="project"
    :onImport="onImport"
  />
  <GlobalEnvDialog v-model:open="globalEnvOpen" />
</template>

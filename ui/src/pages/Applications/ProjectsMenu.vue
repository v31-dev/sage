<script setup lang="ts">
import { ref } from 'vue'
import { Ellipsis, Upload } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import IconButton from '@/components/IconButton.vue'
import ImportDialog from '@/components/ImportDialog.vue'
import { importProject } from '@/services/api'

const props = defineProps<{ loadProjects: () => Promise<void> }>()

const importOpen = ref(false)

async function onImport(fields: { label: string; file: unknown }) {
  await importProject(fields)
  toast.success('Project imported')
  await props.loadProjects()
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem @select="importOpen = true"><Upload />Import project</DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  <ImportDialog
    v-model:open="importOpen"
    title="Import Project"
    kind="project"
    :onImport="onImport"
  />
</template>

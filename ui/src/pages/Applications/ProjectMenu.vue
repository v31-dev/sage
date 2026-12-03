<script setup lang="ts">
import { ref } from 'vue'
import { Download, Ellipsis, Upload } from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import ExportDialog from '@/components/ExportDialog.vue'
import IconButton from '@/components/IconButton.vue'
import ImportDialog from '@/components/ImportDialog.vue'
import { exportProject, importApplication, type ProjectPage } from '@/services/api'

const props = defineProps<{ project: ProjectPage; loadProjects: () => Promise<void> }>()

const exportOpen = ref(false)
const importOpen = ref(false)

async function onImport(fields: { label: string; file: unknown }) {
  await importApplication(props.project.name, fields)
  toast.success('Application imported')
  await props.loadProjects()
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem @select="exportOpen = true"><Download />Export</DropdownMenuItem>
      <DropdownMenuItem @select="importOpen = true">
        <Upload />Import application
      </DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  <ExportDialog
    v-model:open="exportOpen"
    title="Export Project"
    :description="props.project.name"
    :applications="props.project.applications"
    :onExport="applications => exportProject(props.project.name, applications)"
  />
  <ImportDialog
    v-model:open="importOpen"
    title="Import Application"
    :description="props.project.name"
    kind="application"
    :onImport="onImport"
  />
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { Download, Ellipsis } from 'lucide-vue-next'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import ExportDialog from '@/components/ExportDialog.vue'
import IconButton from '@/components/IconButton.vue'
import { exportProject, type ProjectPage } from '@/services/api'

const props = defineProps<{ project: ProjectPage }>()

const exportOpen = ref(false)
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem @select="exportOpen = true"><Download />Export</DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  <ExportDialog
    v-model:open="exportOpen"
    title="Export Project"
    :description="props.project.name"
    :applications="props.project.applications"
    :onExport="applications => exportProject(props.project.name, applications)"
  />
</template>

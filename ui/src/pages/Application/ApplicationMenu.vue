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
import { exportApplication, type Application } from '@/services/api'

const props = defineProps<{ application: Application }>()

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
    title="Export Application"
    :description="`${props.application.project.name} / ${props.application.name}`"
    :onExport="() => exportApplication(props.application.project.name, props.application.name)"
  />
</template>

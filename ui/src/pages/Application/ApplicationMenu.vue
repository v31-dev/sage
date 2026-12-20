<script setup lang="ts">
import { ref } from 'vue'
import { Copy, Download, Ellipsis } from '@lucide/vue'
import { toast } from 'vue-sonner'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import CloneDialog from '@/components/CloneDialog.vue'
import ExportDialog from '@/components/ExportDialog.vue'
import IconButton from '@/components/IconButton.vue'
import {
  cloneApplication,
  exportApplication,
  fetchProjects,
  type Application,
} from '@/services/api'

const props = defineProps<{ application: Application }>()

const exportOpen = ref(false)
const loadingProjects = ref(false)
const cloneOpen = ref(false)
const projects = ref<{ name: string; label: string }[]>([])

// The projects it can go into, loaded as the clone opens.
async function onSelectClone() {
  if (loadingProjects.value) return
  loadingProjects.value = true
  try {
    projects.value = (await fetchProjects()).map(({ name, label }) => ({ name, label }))
    cloneOpen.value = true
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to load projects')
  } finally {
    loadingProjects.value = false
  }
}

async function onClone(fields: { label: string; project: string }) {
  await cloneApplication(props.application.project.name, props.application.name, {
    label: fields.label,
    project: fields.project,
  })
  toast.success('Application cloned')
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <IconButton :icon="Ellipsis" label="More actions" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem @select="exportOpen = true"><Download />Export</DropdownMenuItem>
      <DropdownMenuItem :disabled="loadingProjects" @select="onSelectClone"
        ><Copy />{{ loadingProjects ? 'Loading projects…' : 'Clone' }}</DropdownMenuItem
      >
    </DropdownMenuContent>
  </DropdownMenu>
  <ExportDialog
    v-model:open="exportOpen"
    title="Export Application"
    :description="`${props.application.project.name} / ${props.application.name}`"
    :onExport="() => exportApplication(props.application.project.name, props.application.name)"
  />
  <CloneDialog
    v-model:open="cloneOpen"
    title="Clone Application"
    :description="`${props.application.project.name} / ${props.application.name}`"
    :label="props.application.label"
    :projects="projects"
    :project="props.application.project.name"
    :onClone="onClone"
  />
</template>

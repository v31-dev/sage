<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Trash } from '@lucide/vue'
import {
  Card,
  CardHeader,
  CardTitle,
  CardAction,
  CardContent,
  CardDescription,
} from '@/components/ui/card'

import { type Application, type ApplicationFile, deleteApplicationFile } from '@/services/api'
import SectionTitle from '@/components/SectionTitle.vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import EditButton from '@/components/EditButton.vue'
import FileDialog from './FileDialog.vue'

interface Props {
  application: Application
  file: ApplicationFile
  loadApplication: () => Promise<void>
}

const props = defineProps<Props>()

const name = computed(() => props.file.path.split('/').pop())
const isEditOpen = ref(false)
const saving = ref(false)

async function onConfirmDelete() {
  await deleteApplicationFile(props.application.project.name, props.application.name, props.file.id)
  await props.loadApplication()
  toast.success('File deleted')
}
</script>

<template>
  <Card>
    <CardHeader class="border-b">
      <CardTitle>
        <SectionTitle :title="name" />
      </CardTitle>
      <CardDescription class="text-xs">
        Path: <span class="break-all font-mono" data-file-path>{{ props.file.path }}</span>
      </CardDescription>
      <CardAction>
        <div class="flex items-center gap-1">
          <EditButton :saving="saving" @click="isEditOpen = true" />
          <ConfirmationButton
            triggerText="Delete"
            title="Delete File"
            body="The file is taken out of the containers at their next deploy. This can't be undone."
            :description="props.file.path"
            :icon="Trash"
            icon-only
            destructive
            :onConfirm="onConfirmDelete"
          />
        </div>
      </CardAction>
    </CardHeader>
    <CardContent>
      <pre
        v-if="props.file.content"
        class="max-h-32 overflow-hidden whitespace-pre-wrap wrap-anywhere rounded-md bg-muted p-3 text-xs"
        data-file-content
      ><code>{{ props.file.content }}</code></pre>
      <p v-else class="text-sm text-muted-foreground">Empty</p>
    </CardContent>
  </Card>

  <FileDialog
    v-model:open="isEditOpen"
    v-model:saving="saving"
    :application="props.application"
    :file="props.file"
    :loadApplication="props.loadApplication"
  />
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { Plus } from '@lucide/vue'
import { Button } from '@/components/ui/button'

import { type Application } from '@/services/api'
import FileDialog from './FileDialog.vue'

interface Props {
  application: Application
  loadApplication: () => Promise<void>
}

const props = defineProps<Props>()

const isOpen = ref(false)
</script>

<template>
  <Button size="sm" class="gap-2" @click="isOpen = true">
    <Plus />
    Add File
  </Button>
  <FileDialog
    v-model:open="isOpen"
    :application="props.application"
    :loadApplication="props.loadApplication"
  />
</template>

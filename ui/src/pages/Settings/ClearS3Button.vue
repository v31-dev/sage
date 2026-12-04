<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Trash } from 'lucide-vue-next'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import { watchState } from '@/lib/updates'
import { clearBackups, fetchBackupStatus, type BackupStatus } from '@/services/api'
import { useAppStore } from '@/stores/app'

const appStore = useAppStore()
const configured = computed(() => {
  const state = appStore.info?.settings?.s3?.state
  return state !== undefined && state !== 'not_configured'
})
const isClearing = ref(false)
let stop: (() => void) | undefined

function showStatus(status: BackupStatus) {
  isClearing.value = status.clear_in_progress
}

async function onConfirm() {
  isClearing.value = true
  try {
    await clearBackups()
  } catch (err) {
    isClearing.value = false
    throw err
  }
  toast.success('Clearing S3 backups')
}

onMounted(() => {
  const status = watchState('backup-status', fetchBackupStatus, showStatus)
  stop = status.stop
  status.first.catch(error => console.error('Error checking backup status:', error))
})

onUnmounted(() => stop?.())
</script>

<template>
  <ConfirmationButton
    trigger-text="Clear S3"
    title="Clear S3"
    body="Every platform backup and volume backup in the saved S3 storage is deleted for good. Backups already running finish first."
    confirm-phrase="DELETE S3"
    destructive
    :icon="Trash"
    :disabled="!configured || isClearing"
    :loading="isClearing"
    :on-confirm="onConfirm"
  />
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Spinner } from '@/components/ui/spinner'
import { Play } from '@lucide/vue'

import ActionButton from '@/components/ActionButton.vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import {
  type Application,
  type Container,
  deployApplication,
  deployContainer,
  isBuildActive,
  refusal,
} from '@/services/api'
import { useAppStore } from '@/stores/app'

// Deploy all, or with `container` that container's Deploy; the page is loaded again once it is queued. While a build of
// the application is queued or running it asks first, since a Deploy now cancels that build. A Git application's
// Deploy needs a worker that builds and is online: reachable and set up, as the manager decides it.
const props = defineProps<{
  application: Application
  container?: Container
  loadApplication: () => Promise<void>
}>()

const appStore = useAppStore()
const isRequesting = ref(false)

const containers = computed(() =>
  props.container ? [props.container] : props.application.containers
)
const noBuilder = computed(
  () =>
    props.application.type === 'git' &&
    !(appStore.workers ?? []).some(
      worker =>
        worker.builds &&
        worker.ssh === 'reachable' &&
        worker.setup === 'succeeded' &&
        worker.view.status !== 'removing'
    )
)
// A Docker application deploys its image, a Git one builds its repository's Dockerfile, as the manager requires.
const missingSource = computed(() => {
  const { type, image, repo, path } = props.application
  return type === 'docker' ? !image?.trim() : !(repo?.trim() && path?.trim())
})
// Why it can't be asked now, as the manager would refuse it; empty when it can.
const reason = computed(() => {
  if (appStore.changesRefusal) return appStore.changesRefusal
  if (containers.value.length === 0) return 'No containers to deploy.'
  if (missingSource.value)
    return props.application.type === 'docker'
      ? 'The application has no image.'
      : 'The application has no repository or Dockerfile path.'
  if (noBuilder.value) return 'No worker that builds is online.'
  for (const container of containers.value) {
    const refused = refusal(container, 'deploy')
    if (refused) return `${props.container ? 'This' : 'A'} container is ${refused}.`
  }
  return ''
})
const disabled = computed(() => isRequesting.value || !!reason.value)
const label = computed(() => (props.container ? 'Deploy' : 'Deploy all'))

async function deploy() {
  const { project, name } = props.application
  if (props.container) {
    await deployContainer(project.name, name, props.container.id)
  } else {
    await deployApplication(project.name, name)
  }
  await props.loadApplication()
}

async function onClickDeploy() {
  if (disabled.value) return
  isRequesting.value = true
  try {
    await deploy()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : 'Failed to deploy')
  } finally {
    isRequesting.value = false
  }
}
</script>

<template>
  <ConfirmationButton
    v-if="isBuildActive(props.application.latest_build)"
    :triggerText="label"
    title="Deploy again"
    body="Its image is being built for an earlier Deploy. Deploying again cancels the current build."
    triggerVariant="success"
    triggerClass="flex-1 md:flex-initial"
    :icon="Play"
    :disabled="disabled"
    :disabledReason="reason"
    :onConfirm="deploy"
  />
  <ActionButton
    v-else
    variant="success"
    class="flex-1 md:flex-initial"
    :disabled="disabled"
    :reason="reason"
    @click="onClickDeploy"
  >
    <Spinner v-if="isRequesting" class="animate-spin" />
    <Play v-else />{{ label }}
  </ActionButton>
</template>

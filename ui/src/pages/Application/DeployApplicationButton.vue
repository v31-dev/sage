<script setup lang="ts">
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { Play } from 'lucide-vue-next'

import ConfirmationButton from '@/components/ConfirmationButton.vue'
import {
  type Application,
  type Container,
  deployApplication,
  deployContainer,
  isBuildActive,
  refuses,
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
const disabled = computed(
  () =>
    isRequesting.value ||
    containers.value.length === 0 ||
    missingSource.value ||
    containers.value.some(container => refuses(container, 'deploy')) ||
    noBuilder.value
)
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
    :onConfirm="deploy"
  />
  <Button
    v-else
    size="sm"
    variant="success"
    class="flex-1 md:flex-initial"
    :disabled="disabled"
    @click="onClickDeploy"
  >
    <Spinner v-if="isRequesting" class="animate-spin" />
    <Play v-else />{{ label }}
  </Button>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { toast } from 'vue-sonner'
import { Activity, GitBranch, Hammer, Logs, Trash } from '@lucide/vue'
import {
  Card,
  CardAction,
  CardContent,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import FieldHelp from '@/components/FieldHelp.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { applicationIndicator, buildIndicator } from '@/lib/indicators'
import { type Application, deleteApplication, isBuildActive } from '@/services/api'
import { useAppStore } from '@/stores/app'
import ApplicationMenu from './ApplicationMenu.vue'
import DeployApplicationButton from './DeployApplicationButton.vue'
import EditApplicationButton, { EMERGENCY_MODE_DESCRIPTION } from './EditApplicationButton.vue'
import LatestBuildBanner from './LatestBuildBanner.vue'
import StopApplicationButton from './StopApplicationButton.vue'

interface Props {
  application: Application
  loadApplication: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})

const router = useRouter()
const appStore = useAppStore()
const deleteBackups = ref(false)
const deleteBody = computed(() =>
  appStore.s3Configured
    ? "The application and its volumes are deleted. Backups in the configured S3 store are kept unless you select the option below. This can't be undone."
    : "The application and its volumes are deleted. No S3 store is configured, so any existing backup archives are left untouched. This can't be undone."
)
const applicationPath = computed(
  () => `/applications/${props.application.project.name}/${props.application.name}`
)

// The active build whose Cancel was asked, until it ends or another takes its place.
const cancellingBuildId = ref<string | null>(null)

const latestBuild = computed(() =>
  props.application.type === 'git' ? (props.application.latest_build ?? null) : null
)
const isCancellingLatest = computed(
  () => latestBuild.value !== null && cancellingBuildId.value === latestBuild.value.task_id
)
const showLatestBuild = computed(
  () =>
    latestBuild.value !== null &&
    (isBuildActive(latestBuild.value) || latestBuild.value.status === 'failed')
)
const buildsButtonIndicator = computed(() => {
  if (!latestBuild.value) return undefined
  if (isCancellingLatest.value) return buildIndicator('cancelling')
  if (isBuildActive(latestBuild.value) || latestBuild.value.status === 'failed') {
    return buildIndicator(latestBuild.value.status)
  }
  return undefined
})

watch(latestBuild, build => {
  if (!isBuildActive(build)) cancellingBuildId.value = null
})

async function onLatestBuildCancelled(taskId: string, outcome: 'removed' | 'cancelling') {
  if (latestBuild.value?.task_id !== taskId || !isBuildActive(latestBuild.value)) return
  if (outcome === 'cancelling') cancellingBuildId.value = taskId
  await props.loadApplication()
}

// The limits set, e.g. "512 MB memory · 0.5 CPUs"; empty when none is.
const limits = computed(() => {
  const { memory_limit_mb: memory, cpu_limit: cpus } = props.application
  return [
    memory == null
      ? ''
      : memory % 1024 === 0
        ? `${memory / 1024} GB memory`
        : `${memory} MB memory`,
    cpus == null ? '' : `${cpus} ${cpus === 1 ? 'CPU' : 'CPUs'}`,
  ]
    .filter(Boolean)
    .join(' · ')
})

async function onConfirmDelete() {
  await deleteApplication(
    props.application.project.name,
    props.application.name,
    appStore.s3Configured && deleteBackups.value
  )
  toast.success(`Application ${props.application.name} deleted successfully`)
  router.push('/applications')
}

const repoURL = computed(() => {
  const repo = props.application.repo
  if (!repo) return ''

  const [rawBase, gitref] = repo.split('#')
  const base = rawBase?.replace(/\.git$/, '')

  if (!gitref) return base

  const [branch, path] = gitref.split(':')
  if (!path) return `${base}/tree/${branch}`
  return `${base}/tree/${branch}/${path}`
})
</script>

<template>
  <Card>
    <CardHeader class="border-b">
      <CardTitle>
        <SectionTitle :title="props.application.label" :size="3">
          <StateIndicator v-bind="applicationIndicator(props.application)" show-label />
        </SectionTitle>
      </CardTitle>
      <CardAction>
        <div class="flex items-center gap-1">
          <EditApplicationButton
            :application="props.application"
            :loadApplication="props.loadApplication"
          />
          <ConfirmationButton
            v-model:checked="deleteBackups"
            triggerText="Delete"
            title="Delete Application"
            :body="deleteBody"
            :checkbox-label="appStore.s3Configured ? 'Also delete the S3 backups' : undefined"
            :description="props.application.name"
            :icon="Trash"
            icon-only
            destructive
            :disabled="props.application.container_count > 0"
            disabledReason="An application with containers can't be deleted."
            :onConfirm="onConfirmDelete"
          />
          <ApplicationMenu :application="props.application" />
        </div>
      </CardAction>
    </CardHeader>
    <CardContent class="space-y-4">
      <div v-if="props.application.description">
        <Label>Description</Label>
        <p class="whitespace-pre-wrap text-sm text-muted-foreground">
          {{ props.application.description }}
        </p>
      </div>
      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <div data-name>
          <Label>Name</Label>
          <p class="font-mono text-sm text-muted-foreground break-all">
            {{ props.application.name }}
          </p>
        </div>
        <div>
          <Label>Type</Label>
          <p class="text-sm text-muted-foreground">
            {{ props.application.type || '-' }}
          </p>
        </div>
        <div v-if="props.application.type === 'docker'" class="sm:col-span-2 lg:col-span-1">
          <Label>Image</Label>
          <p class="font-mono text-sm text-muted-foreground break-all">
            {{ props.application.image || '-' }}
          </p>
        </div>
        <div v-if="props.application.type === 'git'">
          <div class="flex items-center gap-2">
            <Label>Repository</Label>
            <a
              v-if="props.application.repo"
              :href="repoURL"
              target="_blank"
              rel="noopener noreferrer"
              aria-label="Open repository"
              class="text-muted-foreground transition-colors hover:text-foreground"
            >
              <GitBranch class="h-4 w-4" />
            </a>
          </div>
          <p class="font-mono text-sm text-muted-foreground break-all">
            {{ props.application.repo || '-' }}
          </p>
        </div>
        <div v-if="props.application.type === 'git'">
          <Label>Path</Label>
          <p class="font-mono text-sm text-muted-foreground">
            {{ props.application.path || '-' }}
          </p>
        </div>
        <div v-if="limits">
          <Label>Limits</Label>
          <p class="text-sm text-muted-foreground">{{ limits }}</p>
        </div>
      </div>
      <div v-if="props.application.command">
        <Label>Command</Label>
        <p class="whitespace-pre-wrap font-mono text-sm text-muted-foreground">
          {{ props.application.command }}
        </p>
      </div>
      <div v-if="props.application.health_check?.mode === 'custom'">
        <Label>Health Check</Label>
        <p class="whitespace-pre-wrap font-mono text-sm text-muted-foreground">
          {{ props.application.health_check.command }}
        </p>
        <p class="text-sm text-muted-foreground">
          every {{ props.application.health_check.interval }} s · timeout
          {{ props.application.health_check.timeout }} s ·
          {{ props.application.health_check.retries }}
          {{ props.application.health_check.retries === 1 ? 'retry' : 'retries' }} · start period
          {{ props.application.health_check.start_period }} s
        </p>
      </div>
      <div v-if="props.application.emergency_mode" data-emergency-mode>
        <div class="flex items-center gap-1.5">
          <Label>Emergency Mode</Label>
          <FieldHelp :text="EMERGENCY_MODE_DESCRIPTION" />
        </div>
        <div class="mt-1">
          <StateIndicator state="warning" label="Enabled" show-label />
        </div>
      </div>
      <LatestBuildBanner
        v-if="showLatestBuild && latestBuild"
        :project="props.application.project.name"
        :application="props.application.name"
        :applicationLabel="props.application.label"
        :build="latestBuild"
        :cancelling="isCancellingLatest"
        @cancelled="onLatestBuildCancelled"
      />
    </CardContent>
    <CardFooter
      class="border-t flex flex-col md:flex-row justify-between items-center gap-2 md:gap-0"
    >
      <div class="flex w-full gap-1 md:w-auto">
        <DeployApplicationButton
          :application="props.application"
          :loadApplication="props.loadApplication"
        />
        <StopApplicationButton
          :application="props.application"
          :loadApplication="props.loadApplication"
        />
      </div>
      <div class="flex w-full gap-1 md:w-auto">
        <Button
          v-if="props.application.type === 'git'"
          as-child
          size="sm"
          class="flex-1 md:flex-initial"
          variant="outline"
          data-builds-button
        >
          <RouterLink :to="`${applicationPath}/builds`">
            <Hammer />Builds
            <StateIndicator v-if="buildsButtonIndicator" v-bind="buildsButtonIndicator" />
          </RouterLink>
        </Button>
        <Button as-child size="sm" class="flex-1 md:flex-initial" variant="outline">
          <RouterLink :to="`${applicationPath}/logs`"><Logs />Logs</RouterLink>
        </Button>
        <Button as-child size="sm" class="flex-1 md:flex-initial" variant="outline">
          <RouterLink :to="`${applicationPath}/metrics`"><Activity />Metrics</RouterLink>
        </Button>
      </div>
    </CardFooter>
  </Card>
</template>

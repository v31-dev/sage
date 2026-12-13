<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { Badge } from '@/components/ui/badge'

import StateIndicator from '@/components/StateIndicator.vue'
import { type Container, OPERATION_LABELS } from '@/services/api'
import { formatDateStringAgo } from '@/lib/utils'
import { useAppStore } from '@/stores/app'

// A container's state as the manager decides it, as badges: its headline, labelled by its reason with the reason in full
// in its tooltip, how its configuration compares with its deployment, and Docker's current state when it is in error;
// then when it was deployed, and the requests waiting their turn on it.
const props = defineProps<{
  container: Container
}>()

const appStore = useAppStore()

const CONFIGS: Partial<Record<Container['view']['config'], string>> = {
  dirty: 'Configuration changed',
  not_deployed: 'Not deployed',
}

// What each reason means; `detail` when the manager's detail reads as part of it.
const REASONS: Record<string, { text: string; detail?: boolean }> = {
  restored: { text: 'Its deployment is from before the platform was restored' },
  authority: { text: 'Another Sage manages it' },
  invalid_record: { text: "Its state on its worker can't be read, so it is being stopped" },
  backup_interrupted: {
    text: 'An automatic backup was cut off; it is being started again as it was',
  },
  interrupted: { text: 'Its last action was cut off, so it is being stopped' },
  failed: { text: 'The last operation failed', detail: true },
  unreachable: { text: "Its worker can't be reached" },
  unexpected_running: { text: 'It is running though it was stopped' },
  unexpected_exit: { text: 'It stopped unexpectedly' },
  unexpected_deployment: { text: 'It is running a deployment it was not deployed with' },
  unhealthy: { text: 'Its health check is failing' },
}

const indicator = computed(() =>
  appStore.containerIndicator(props.container.view.headline, props.container.view.reason)
)

const reason = computed(() => {
  const { reason, detail } = props.container.view
  if (!reason) return ''
  const meaning = REASONS[reason]
  if (!meaning) return reason
  return meaning.detail && detail ? `${meaning.text}: ${detail}` : `${meaning.text}.`
})

// Docker's current state, only in error: otherwise the headline says it, and a state that isn't current proves nothing.
const runtime = computed(() => {
  const { knowledge, reading } = props.container.runtime
  if (knowledge !== 'known' || !reading || props.container.view.headline !== 'error') return ''
  const exit =
    reading.state !== 'running' && reading.exit_code !== null
      ? ` (${reading.exit_code}${reading.oom_killed ? ', out of memory' : ''})`
      : ''
  return `Docker: ${reading.state === 'absent' ? 'not on its worker' : `${reading.state}${exit}`}`
})

const deployedAt = computed(() => props.container.target.record?.applied?.committed_at ?? null)
</script>

<template>
  <div class="space-y-2" data-container-status>
    <div class="flex flex-wrap items-center gap-2">
      <StateIndicator v-bind="indicator" :tooltip="reason" show-label />
      <Badge v-if="CONFIGS[props.container.view.config]" variant="outline" data-config>
        {{ CONFIGS[props.container.view.config] }}
      </Badge>
      <Badge v-if="runtime" variant="outline" data-runtime>{{ runtime }}</Badge>
    </div>
    <p v-if="deployedAt" class="text-sm text-muted-foreground">
      Deployed {{ formatDateStringAgo(deployedAt) }}
    </p>
    <div
      v-for="request in props.container.queued"
      :key="request.task_id"
      class="flex items-center justify-between gap-2 text-sm"
      data-queued
    >
      <span class="text-muted-foreground">
        {{ OPERATION_LABELS[request.operation] }} waiting<template v-if="request.after">
          for
          <RouterLink
            :to="{
              path: `/applications/${props.container.application.project.name}/${props.container.application.name}/builds`,
              query: { build: request.after },
            }"
            class="underline decoration-muted-foreground/50 underline-offset-4 hover:text-foreground hover:decoration-foreground"
            data-waiting-build
            >its build</RouterLink
          ></template
        >
      </span>
    </div>
  </div>
</template>

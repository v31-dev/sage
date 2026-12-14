<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { Badge } from '@/components/ui/badge'

import StateIndicator from '@/components/StateIndicator.vue'
import { type Container, OPERATION_LABELS } from '@/services/api'
import { containerIndicator, containerReason } from '@/lib/indicators'
import { ENTITY_LINK_CLASS } from '@/lib/tone'
import { formatDateStringAgo } from '@/lib/utils'

// A container's state as the manager decides it, as badges: its headline, labelled by its reason with the reason in full
// in its tooltip, how its configuration compares with its deployment, and Docker's current state when it is in error;
// then when it was deployed, and the requests waiting their turn on it.
const props = defineProps<{
  container: Container
}>()

const CONFIGS: Partial<Record<Container['view']['config'], string>> = {
  dirty: 'Configuration changed',
  not_deployed: 'Not deployed',
}

const indicator = computed(() =>
  containerIndicator(props.container.view.headline, props.container.view.reason)
)

const reason = computed(() => containerReason(props.container.view))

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
            :class="ENTITY_LINK_CLASS"
            data-waiting-build
            >its build</RouterLink
          ></template
        >
      </span>
    </div>
  </div>
</template>

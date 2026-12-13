<script setup lang="ts">
import { computed } from 'vue'
import { ExternalLink } from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import { Card, CardAction, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import CancelBuildButton from '@/components/CancelBuildButton.vue'
import CopyButton from '@/components/CopyButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { buildIndicator } from '@/lib/indicators'
import { ENTITY_LINK_CLASS, TONES } from '@/lib/tone'
import { formatDate } from '@/lib/utils'
import { buildCommitLabel, isBuildActive, type Build } from '@/services/api'
import { duration } from '@/pages/Tasks/times'

const props = defineProps<{
  project: string
  application: string
  applicationLabel: string
  build: Build
  cancelling: boolean
}>()

const emit = defineEmits<{
  cancelled: [outcome: 'removed' | 'cancelling']
}>()

const indicator = computed(() =>
  buildIndicator(props.cancelling ? 'cancelling' : props.build.status)
)
const cancellable = computed(() => isBuildActive(props.build) && !props.cancelling)
const heading = computed(
  () =>
    buildCommitLabel(props.build) ||
    (props.build.status === 'queued' ? 'Queued build' : props.build.task_id)
)

const times = computed(() => {
  const shown: { label: string; value: string }[] = []
  if (props.build.status === 'queued' && props.build.queued_at)
    shown.push({ label: 'Queued', value: formatDate(props.build.queued_at) })
  if (props.build.started_at)
    shown.push({ label: 'Started', value: formatDate(props.build.started_at) })
  if (props.build.started_at && props.build.finished_at)
    shown.push({
      label: 'Duration',
      value: duration(props.build.started_at, props.build.finished_at),
    })
  return shown
})
</script>

<template>
  <Card data-build-card>
    <CardHeader class="border-b">
      <CardTitle class="flex flex-wrap items-center gap-2">
        <StateIndicator v-bind="indicator" show-label />
        <span class="font-mono text-sm" data-commit>
          <a
            v-if="props.build.commit_url"
            :href="props.build.commit_url"
            target="_blank"
            rel="noopener noreferrer"
            :class="['inline-flex items-center gap-1', ENTITY_LINK_CLASS]"
          >
            {{ heading }}
            <ExternalLink class="h-3.5 w-3.5 shrink-0" />
          </a>
          <span v-else>{{ heading }}</span>
        </span>
        <Badge v-if="props.build.deployed_on.length" variant="secondary" data-deployed-on>
          Deployed on {{ props.build.deployed_on.join(', ') }}
        </Badge>
      </CardTitle>
      <CardAction v-if="cancellable">
        <CancelBuildButton
          :project="props.project"
          :application="props.application"
          :applicationLabel="props.applicationLabel"
          :taskId="props.build.task_id"
          @cancelled="outcome => emit('cancelled', outcome)"
        />
      </CardAction>
    </CardHeader>
    <CardContent class="space-y-3">
      <dl class="grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:grid-cols-4">
        <div>
          <dt class="text-muted-foreground">Worker</dt>
          <dd class="mt-0.5">
            <RouterLink :to="`/workers/${props.build.worker}`" :class="ENTITY_LINK_CLASS">
              {{ props.build.worker }}
            </RouterLink>
          </dd>
        </div>
        <div v-for="time in times" :key="time.label">
          <dt class="text-muted-foreground">{{ time.label }}</dt>
          <dd class="mt-0.5">{{ time.value }}</dd>
        </div>
        <div v-if="props.build.digest" data-digest>
          <dt class="text-muted-foreground">Digest</dt>
          <dd class="mt-0.5 font-mono" :title="props.build.digest">
            {{ props.build.digest.replace('sha256:', '').slice(0, 12) }}
          </dd>
        </div>
        <div data-build-id>
          <dt class="text-muted-foreground">Build ID</dt>
          <dd class="mt-0.5 inline-flex items-center gap-1 font-mono text-muted-foreground">
            <span>{{ props.build.task_id }}</span>
            <CopyButton :text="props.build.task_id" compact />
          </dd>
        </div>
      </dl>

      <p
        v-if="props.build.reason"
        :class="[
          'whitespace-normal break-words text-xs',
          props.build.status === 'failed' ? TONES.error.text : TONES.neutral.text,
        ]"
        data-reason
      >
        {{ props.build.reason }}
      </p>
      <p
        v-if="props.build.deploys.length"
        class="whitespace-normal text-xs text-muted-foreground"
        data-deploys
      >
        Deploys waiting on {{ props.build.deploys.map(deploy => deploy.worker).join(', ') }}
      </p>
    </CardContent>
  </Card>
</template>

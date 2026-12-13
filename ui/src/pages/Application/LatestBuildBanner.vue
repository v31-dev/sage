<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { ArrowRight, ExternalLink } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import CancelBuildButton from '@/components/CancelBuildButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { TONES } from '@/lib/tone'
import { formatDateStringAgo } from '@/lib/utils'
import { type Build, buildCommitLabel, isBuildActive } from '@/services/api'
import { useAppStore } from '@/stores/app'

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

const appStore = useAppStore()

const commit = computed(() => buildCommitLabel(props.build))
const when = computed(() => {
  const ts = props.build.finished_at ?? props.build.started_at ?? props.build.queued_at
  return ts ? formatDateStringAgo(ts) : ''
})
const active = computed(() => isBuildActive(props.build))
</script>

<template>
  <div
    :class="[
      'rounded-md border p-3 space-y-2',
      props.build.status === 'failed'
        ? 'border-destructive/40 bg-destructive/5'
        : 'border-border bg-muted/30',
    ]"
    data-latest-build
  >
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        <StateIndicator
          v-bind="appStore.buildIndicator(props.cancelling ? 'cancelling' : props.build.status)"
          show-label
        />
        <span v-if="commit" class="font-mono font-medium">{{ commit }}</span>
        <a
          v-if="props.build.commit_url"
          :href="props.build.commit_url"
          target="_blank"
          rel="noopener noreferrer"
          title="View commit"
          aria-label="View commit"
          class="text-muted-foreground hover:text-foreground transition-colors"
        >
          <ExternalLink class="w-3.5 h-3.5" />
        </a>
        <span class="text-muted-foreground">on {{ props.build.worker }}</span>
        <span v-if="when" class="text-muted-foreground"> · {{ when }} </span>
      </div>
      <div class="flex items-center gap-1">
        <Button as-child size="sm" variant="outline" data-latest-build-logs>
          <RouterLink
            :to="{
              path: `/applications/${props.project}/${props.application}/builds`,
              query: { build: props.build.task_id },
            }"
          >
            View logs<ArrowRight />
          </RouterLink>
        </Button>
        <CancelBuildButton
          v-if="active && !props.cancelling"
          :project="props.project"
          :application="props.application"
          :applicationLabel="props.applicationLabel"
          :taskId="props.build.task_id"
          @cancelled="outcome => emit('cancelled', outcome)"
        />
      </div>
    </div>
    <p
      v-if="props.build.reason"
      :class="[
        'text-xs whitespace-normal break-words',
        props.build.status === 'failed' ? TONES.error.text : TONES.neutral.text,
      ]"
      data-latest-build-reason
    >
      {{ props.build.reason }}
    </p>
  </div>
</template>

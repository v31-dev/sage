<script setup lang="ts">
import { computed } from 'vue'
import {
  Card,
  CardHeader,
  CardTitle,
  CardAction,
  CardContent,
  CardFooter,
} from '@/components/ui/card'
import { RouterLink } from 'vue-router'
import { ExternalLink } from '@lucide/vue'

import { Alert, AlertDescription } from '@/components/ui/alert'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import { containerEventDetails, formatContainerEventOption } from '@/lib/events'
import { workerIndicator as toWorkerIndicator } from '@/lib/indicators'
import { ENTITY_LINK_CLASS } from '@/lib/tone'
import { useAppStore } from '@/stores/app'
import DeleteContainerButton from './DeleteContainerButton.vue'
import ContainerMenu from './ContainerMenu.vue'
import DeployApplicationButton from './DeployApplicationButton.vue'
import StopApplicationButton from './StopApplicationButton.vue'
import {
  acknowledgeRestore,
  type Application,
  buildCommitLabel,
  type Container,
  type Domain,
  fetchContainerEvents,
  refusal,
} from '@/services/api'
import ContainerStatus from '@/components/ContainerStatus.vue'
import CopyableId from '@/components/CopyableId.vue'
import DomainCard from '@/components/DomainCard.vue'
import DomainDialog from '@/components/DomainDialog.vue'
import ResourceEventsButton from '@/components/ResourceEventsButton.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import StateIndicator from '@/components/StateIndicator.vue'

interface Props {
  application: Application
  container: Container
  loadApplication: () => Promise<void>
}

const props = withDefaults(defineProps<Props>(), {})

const loadEvents = (afterId?: number) =>
  fetchContainerEvents(
    props.container.application.project.name,
    props.container.application.name,
    props.container.id,
    afterId
  )

const appStore = useAppStore()

const TYPE_ORDER: Record<Domain['type'], number> = { public: 0, internal: 1, tcp: 2 }

// Public names first, then internal and TCP ones, each in the order the manager sends them (by name).
const domains = computed(() =>
  [...props.container.domains].sort((a, b) => TYPE_ORDER[a.type] - TYPE_ORDER[b.type])
)

// The status of the container's worker in the list of workers; none before the list has loaded.
const workerIndicator = computed(() => {
  const status = appStore.workerStatus(props.container.worker.hostname)
  return status ? toWorkerIndicator(status) : undefined
})

const buildCommit = computed(() =>
  props.container.build ? buildCommitLabel(props.container.build) : ''
)

// Why the restore can't be acknowledged now, which its container's Stop does; empty when it can.
const acknowledgeRefusal = computed(() => {
  const refused = refusal(props.container, 'stop')
  return refused ? `This container is ${refused}.` : ''
})

async function onAcknowledgeRestore() {
  const { application, id, restore_incident } = props.container
  if (!restore_incident) return
  await acknowledgeRestore(application.project.name, application.name, id, restore_incident)
  await props.loadApplication()
}
</script>

<template>
  <Card data-container>
    <CardHeader class="flex items-start justify-between border-b">
      <div class="min-w-0 flex-1 space-y-3">
        <CardTitle class="min-w-0">
          <ContainerStatus :container="props.container" />
        </CardTitle>
        <dl class="grid grid-cols-[max-content_minmax(0,1fr)] items-center gap-x-4 gap-y-1 text-sm">
          <dt class="text-muted-foreground">Worker</dt>
          <dd class="flex min-w-0 flex-wrap items-center gap-2">
            <RouterLink
              :to="`/workers/${props.container.worker.hostname}`"
              :class="['min-w-0 truncate', ENTITY_LINK_CLASS]"
              data-worker
            >
              {{ props.container.worker.hostname }}
            </RouterLink>
            <StateIndicator v-if="workerIndicator" v-bind="workerIndicator" show-label />
          </dd>
          <dt class="text-muted-foreground">ID</dt>
          <dd class="flex min-w-0"><CopyableId :id="props.container.id" /></dd>
          <template v-if="props.application.type === 'git' && props.container.build">
            <dt class="text-muted-foreground">Build</dt>
            <dd class="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs">
              <RouterLink
                v-if="props.container.build.exists"
                :to="{
                  path: `/applications/${props.application.project.name}/${props.application.name}/builds`,
                  query: { build: props.container.build.task_id },
                }"
                :class="['font-mono', ENTITY_LINK_CLASS]"
                data-deployed-build
              >
                {{ buildCommit || props.container.build.task_id }}
              </RouterLink>
              <span
                v-else
                class="text-muted-foreground"
                :title="props.container.build.task_id"
                data-deployed-build-removed
              >
                History pruned
              </span>
              <a
                v-if="props.container.build.commit_url"
                :href="props.container.build.commit_url"
                target="_blank"
                rel="noopener noreferrer"
                title="View commit"
                aria-label="View commit"
                class="-my-1 inline-flex size-6 items-center justify-center text-muted-foreground hover:text-foreground transition-colors"
                data-deployed-commit
              >
                <ExternalLink class="w-3 h-3 shrink-0" />
              </a>
            </dd>
          </template>
        </dl>
      </div>
      <CardAction class="shrink-0">
        <div class="flex items-center gap-1">
          <DeleteContainerButton
            :application="props.application"
            :container="props.container"
            :loadApplication="props.loadApplication"
          />
          <ContainerMenu :container="props.container" />
        </div>
      </CardAction>
    </CardHeader>
    <CardFooter class="flex-col space-y-4">
      <Alert v-if="props.container.restore_incident" variant="destructive">
        <AlertDescription class="gap-3">
          <p>
            A volume restore did not finish. Check the data before allowing deployments and backups
            again.
          </p>
          <ConfirmationButton
            :key="props.container.restore_incident"
            triggerText="Acknowledge restore"
            triggerVariant="outline"
            triggerClass="w-full text-foreground"
            title="Acknowledge incomplete restore?"
            :description="`${props.container.application.label} on ${props.container.worker.hostname}`"
            body="The volume may contain only part of its data. Acknowledging stops the container if it still runs, and allows deployments, restores and scheduled or manual backups again. It does not repair the data."
            confirmText="Acknowledge"
            destructive
            :disabled="!!acknowledgeRefusal"
            :disabledReason="acknowledgeRefusal"
            :onConfirm="onAcknowledgeRestore"
          />
        </AlertDescription>
      </Alert>
      <div class="grid w-full grid-cols-2 gap-1">
        <DeployApplicationButton
          :application="props.application"
          :container="props.container"
          :loadApplication="props.loadApplication"
        />
        <StopApplicationButton
          :application="props.application"
          :container="props.container"
          :loadApplication="props.loadApplication"
        />
      </div>
      <ResourceEventsButton
        :key="props.container.id"
        :title="`Event Logs · ${props.container.application.label} · ${props.container.worker.hostname}`"
        :topic="`container-events:${props.container.id}`"
        :scope="props.container.scope"
        :load="loadEvents"
        :format-option="formatContainerEventOption"
        :details="containerEventDetails"
        class="w-full min-w-0"
      />
    </CardFooter>
    <CardContent class="space-y-4 border-t pt-6" data-domains>
      <div class="flex items-center justify-between gap-2">
        <SectionTitle title="Domains" />
        <DomainDialog
          :container="{ id: props.container.id, worker: props.container.worker.hostname }"
          :reload="props.loadApplication"
        />
      </div>
      <DomainCard
        v-for="domain in domains"
        :key="domain.id"
        :domain="domain"
        in-container
        :reload="props.loadApplication"
      />
    </CardContent>
  </Card>
</template>

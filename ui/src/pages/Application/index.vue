<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import SectionTitle from '@/components/SectionTitle.vue'
import { useWatchedState } from '@/composables/useWatchedState'
import { fetchApplication, type Application } from '@/services/api'
import AddContainerButton from './AddContainerButton.vue'
import AddFileButton from './AddFileButton.vue'
import AddVolumeButton from './AddVolumeButton.vue'
import ApplicationHeader from './ApplicationHeader.vue'
import ContainerCard from './ContainerCard.vue'
import FileCard from './FileCard.vue'
import KeptVolumeCard from './KeptVolumeCard.vue'
import ResponseHeadersCard from './ResponseHeadersCard.vue'
import VolumeCard from './VolumeCard.vue'

const route = useRoute()
const projectName = computed(() => String(route.params.projectId))
const appName = computed(() => String(route.params.appId))

const {
  data: application,
  loading: isLoading,
  error: loadError,
  notFound: isNotFound,
  refresh: loadApplication,
} = useWatchedState<Application>({
  topic: () => `application:${projectName.value}/${appName.value}`,
  load: () => fetchApplication(projectName.value, appName.value),
  trackNotFound: true,
  errorMessage: 'Failed to load application',
  onError: err => console.error('Failed to load application:', err),
})
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading application..." />

    <PageState
      v-else-if="loadError"
      kind="error"
      title="Failed to load application"
      :description="loadError"
    />

    <PageState
      v-else-if="isNotFound"
      kind="notFound"
      :title="`Application ${appName} not found`"
      action-label="Back to Applications"
      action-to="/applications"
    />

    <div v-else-if="application" class="space-y-6">
      <ApplicationHeader :application="application" :loadApplication="loadApplication" />

      <!-- Containers -->
      <section class="space-y-4">
        <div class="flex items-center justify-between">
          <SectionTitle
            title="Containers"
            :size="4"
            tooltip="Application needs to be deployed again if configuration is modified."
          />
          <AddContainerButton :application="application" :loadApplication="loadApplication" />
        </div>

        <PageState
          v-if="application.containers.length === 0"
          kind="empty"
          title="No containers"
          description="Add a container on a worker to deploy this application."
        />

        <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          <ContainerCard
            v-for="container in application.containers"
            :key="container.id"
            :application="application"
            :container="container"
            :loadApplication="loadApplication"
            class="flex flex-col"
          />
        </div>
      </section>

      <!-- Volumes -->
      <section class="space-y-4">
        <div class="flex items-center justify-between">
          <SectionTitle
            title="Volumes"
            :size="4"
            tooltip="Application needs to be deployed again if Volume configuration is modified."
          />
          <AddVolumeButton :application="application" :loadApplication="loadApplication" />
        </div>

        <p v-if="application.volumes.length === 0" class="text-sm text-muted-foreground">
          No volumes configured.
        </p>

        <div
          v-if="application.volumes.length > 0 || application.kept_volumes.length > 0"
          class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3"
        >
          <VolumeCard
            v-for="volume in application.volumes"
            :key="volume.name"
            :application="application"
            :volume="volume"
            :loadApplication="loadApplication"
          />
          <KeptVolumeCard
            v-for="volume in application.kept_volumes"
            :key="volume.id"
            :application="application"
            :volume="volume"
            :loadApplication="loadApplication"
          />
        </div>
      </section>

      <!-- Files -->
      <section class="space-y-4">
        <div class="flex items-center justify-between">
          <SectionTitle
            title="Files"
            :size="4"
            tooltip="Mounted read-only in each container. Application needs to be deployed again if a file is modified."
          />
          <AddFileButton :application="application" :loadApplication="loadApplication" />
        </div>

        <p v-if="application.files.length === 0" class="text-sm text-muted-foreground">
          No files configured.
        </p>

        <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          <FileCard
            v-for="file in application.files"
            :key="file.id"
            :application="application"
            :file="file"
            :loadApplication="loadApplication"
          />
        </div>
      </section>

      <!-- Response Headers -->
      <ResponseHeadersCard :application="application" :loadApplication="loadApplication" />
    </div>
  </PageShell>
</template>

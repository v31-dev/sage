<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { useWatchedState } from '@/composables/useWatchedState'

import { fetchApplication, type Application } from '@/services/api'
import ApplicationHeader from './ApplicationHeader.vue'
import AddContainerButton from './AddContainerButton.vue'
import ContainerCard from './ContainerCard.vue'
import AddVolumeButton from './AddVolumeButton.vue'
import VolumeCard from './VolumeCard.vue'
import ResponseHeadersCard from './ResponseHeadersCard.vue'
import SectionTitle from '@/components/SectionTitle.vue'

const route = useRoute()
const router = useRouter()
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

function goBack() {
  router.push('/applications')
}
</script>

<template>
  <main class="flex-1 px-4 py-8 relative">
    <div class="mx-auto space-y-6 max-w-7xl">
      <!-- Loading State -->
      <div v-if="isLoading" class="absolute inset-0 z-50 flex items-center justify-center">
        <div class="flex flex-col items-center gap-4">
          <Spinner />
          <p class="text-sm text-muted-foreground">Loading application...</p>
        </div>
      </div>

      <!-- Content -->
      <Card v-else-if="loadError">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="text-muted-foreground text-lg mb-4">Failed to load application</p>
          <p class="text-sm text-muted-foreground">{{ loadError }}</p>
        </CardContent>
      </Card>

      <div v-else-if="application" class="space-y-6">
        <!-- Application Header -->
        <ApplicationHeader :application="application" :loadApplication="loadApplication" />

        <!-- Volumes -->
        <div class="space-y-4">
          <div class="flex justify-between items-center">
            <SectionTitle
              title="Volumes"
              :size="4"
              tooltip="Application needs to be deployed again if Volume configuration is modified."
            />
            <!-- Add Volume Button -->
            <AddVolumeButton :application="application" :loadApplication="loadApplication" />
          </div>

          <!-- Empty Volumes State -->
          <div
            v-if="application.volumes.length === 0"
            class="flex items-center justify-center py-8"
          >
            <Card class="w-full">
              <CardContent class="flex flex-col items-center justify-center py-12">
                <p class="text-muted-foreground text-lg">No volumes</p>
              </CardContent>
            </Card>
          </div>

          <!-- Volumes Grid -->
          <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            <VolumeCard
              v-for="volume in application.volumes"
              :key="volume.name"
              :application="application"
              :volume="volume"
              :loadApplication="loadApplication"
            />
          </div>
        </div>

        <!-- Containers -->
        <div class="space-y-4">
          <div class="flex justify-between items-center">
            <SectionTitle
              title="Containers"
              :size="4"
              tooltip="Application needs to be deployed again if configuration is modified."
            />
            <!-- Add Container Button -->
            <AddContainerButton :application="application" :loadApplication="loadApplication" />
          </div>

          <!-- Empty Containers State -->
          <div
            v-if="application.containers.length === 0"
            class="flex items-center justify-center py-8"
          >
            <Card class="w-full">
              <CardContent class="flex flex-col items-center justify-center py-12">
                <p class="text-muted-foreground text-lg">No containers</p>
              </CardContent>
            </Card>
          </div>

          <!-- Containers Grid -->
          <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            <ContainerCard
              v-for="container in application.containers"
              :key="container.id"
              :application="application"
              :container="container"
              :loadApplication="loadApplication"
              class="flex flex-col"
            />
          </div>
        </div>

        <!-- Response Headers -->
        <ResponseHeadersCard :application="application" :loadApplication="loadApplication" />
      </div>

      <!-- Error/Not Found State -->
      <Card v-else-if="isNotFound">
        <CardContent class="flex flex-col items-center justify-center py-12">
          <p class="text-muted-foreground text-lg mb-4">Application {{ appName }} not found</p>
          <Button size="sm" variant="outline" @click="goBack"> Back to Applications </Button>
        </CardContent>
      </Card>
    </div>
  </main>
</template>

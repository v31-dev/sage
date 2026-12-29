<script setup lang="ts">
import { computed } from 'vue'
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import SectionTitle from '@/components/SectionTitle.vue'
import type { ProjectPage } from '@/services/api'
import AddApplicationButton from './AddApplicationButton.vue'
import ApplicationCard from './ApplicationCard.vue'
import DeleteProjectButton from './DeleteProjectButton.vue'
import EditProjectButton from './EditProjectButton.vue'
import ProjectMenu from './ProjectMenu.vue'

const props = defineProps<{
  project: ProjectPage
  applications?: ProjectPage['applications']
}>()

const emit = defineEmits<{
  changed: []
}>()

const visibleApplications = computed(() => props.applications ?? props.project.applications)
</script>

<template>
  <Card>
    <CardHeader class="border-b">
      <CardTitle><SectionTitle :title="props.project.label" :size="3" /></CardTitle>
      <CardDescription class="text-xs">
        Name: <span class="break-all font-mono" data-name>{{ props.project.name }}</span>
      </CardDescription>
      <CardDescription v-if="props.project.description">
        {{ props.project.description }}
      </CardDescription>
      <CardAction>
        <div class="flex items-center gap-1">
          <AddApplicationButton :project="props.project" @changed="emit('changed')" />
          <EditProjectButton :project="props.project" @changed="emit('changed')" />
          <DeleteProjectButton :project="props.project" @changed="emit('changed')" />
          <ProjectMenu :project="props.project" @changed="emit('changed')" />
        </div>
      </CardAction>
    </CardHeader>
    <CardContent>
      <p v-if="visibleApplications.length === 0" class="text-sm text-muted-foreground">
        No applications
      </p>
      <div v-else class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
        <ApplicationCard
          v-for="app in visibleApplications"
          :key="app.name"
          :application="app"
          :project="props.project"
        />
      </div>
    </CardContent>
  </Card>
</template>

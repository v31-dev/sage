<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Boxes, Search, X } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import { fetchProjects, type ProjectPage } from '@/services/api'
import AddProjectButton from './AddProjectButton.vue'
import ProjectCard from './ProjectCard.vue'
import ProjectsMenu from './ProjectsMenu.vue'

const route = useRoute()
const router = useRouter()

const projects = ref<ProjectPage[]>([])
const isLoading = ref(true)
const loadError = ref('')
const search = ref('')

const projectFilter = computed(() =>
  typeof route.query.project === 'string' ? route.query.project.trim() : ''
)

const filteredProjects = computed<
  Array<{ project: ProjectPage; applications: ProjectPage['applications'] }>
>(() => {
  const byProject = projectFilter.value
    ? projects.value.filter(project => project.name === projectFilter.value)
    : projects.value

  const term = search.value.trim().toLowerCase()
  if (!term) return byProject.map(project => ({ project, applications: project.applications }))

  return byProject.flatMap(project => {
    const projectMatches =
      project.name.toLowerCase().includes(term) ||
      project.label.toLowerCase().includes(term) ||
      (project.description?.toLowerCase().includes(term) ?? false)

    if (projectMatches) return [{ project, applications: project.applications }]

    const matchingApps = project.applications.filter(
      app =>
        app.name.toLowerCase().includes(term) ||
        app.label.toLowerCase().includes(term) ||
        (app.description?.toLowerCase().includes(term) ?? false) ||
        (app.image?.toLowerCase().includes(term) ?? false) ||
        (app.repo?.toLowerCase().includes(term) ?? false)
    )
    return matchingApps.length > 0 ? [{ project, applications: matchingApps }] : []
  })
})

const hasActiveFilter = computed(() => Boolean(search.value.trim() || projectFilter.value))

let lastLoad = 0

async function loadProjects() {
  const load = ++lastLoad
  try {
    const next = await fetchProjects()
    if (load === lastLoad) {
      projects.value = next
      loadError.value = ''
    }
  } catch (err) {
    console.error('Failed to load projects:', err)
    if (load === lastLoad && projects.value.length === 0) {
      loadError.value = err instanceof Error ? err.message : 'Failed to load applications'
    }
  } finally {
    if (load === lastLoad) isLoading.value = false
  }
}

function clearProjectFilter() {
  const nextQuery = { ...route.query }
  delete nextQuery.project
  router.replace({ query: nextQuery })
}

function clearAllFilters() {
  search.value = ''
  if (projectFilter.value) clearProjectFilter()
}

onMounted(() => {
  void loadProjects()
})
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading applications..." />

    <PageState
      v-else-if="loadError"
      kind="error"
      title="Failed to load applications"
      :description="loadError"
      action-label="Retry"
      @action="loadProjects"
    />

    <template v-else>
      <div class="flex items-center gap-2">
        <div class="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <InputGroup v-if="projects.length > 0" class="w-full sm:max-w-xs">
            <InputGroupAddon>
              <Search class="size-4 text-muted-foreground" />
            </InputGroupAddon>
            <InputGroupInput
              v-model="search"
              type="search"
              aria-label="Filter projects and applications"
              placeholder="Search projects, apps…"
            />
            <InputGroupAddon v-if="search" align="inline-end">
              <Button
                variant="ghost"
                size="icon"
                class="size-6"
                aria-label="Clear search"
                @click="search = ''"
              >
                <X class="size-3.5" />
              </Button>
            </InputGroupAddon>
          </InputGroup>

          <Badge v-if="projectFilter" variant="secondary" class="gap-1 py-1" data-project-filter>
            Project: {{ projectFilter }}
            <button
              type="button"
              class="rounded-full p-0.5 hover:bg-muted-foreground/20"
              aria-label="Clear project filter"
              @click="clearProjectFilter"
            >
              <X class="size-3" />
            </button>
          </Badge>
        </div>

        <div class="flex shrink-0 items-center gap-1">
          <AddProjectButton @changed="loadProjects" />
          <ProjectsMenu @changed="loadProjects" />
        </div>
      </div>

      <PageState
        v-if="projects.length === 0"
        kind="empty"
        :icon="Boxes"
        title="No projects yet"
        description="Create a project to organize and deploy your applications."
      />

      <PageState
        v-else-if="filteredProjects.length === 0"
        kind="empty"
        title="No matching projects or applications"
        :description="
          hasActiveFilter ? 'Try a different search term or clear the active filter.' : undefined
        "
        action-label="Clear filters"
        @action="clearAllFilters"
      />

      <ProjectCard
        v-for="entry in filteredProjects"
        v-else
        :key="entry.project.name"
        :project="entry.project"
        :applications="entry.applications"
        @changed="loadProjects"
      />
    </template>
  </PageShell>
</template>

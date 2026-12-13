<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { Container, GitBranch } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import SectionTitle from '@/components/SectionTitle.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { applicationIndicator } from '@/lib/indicators'
import type { ApplicationSummary, Project } from '@/services/api'

const props = defineProps<{
  project: Project
  application: ApplicationSummary
}>()

const source = computed(() =>
  props.application.type === 'git' ? props.application.repo : props.application.image
)
</script>

<template>
  <RouterLink
    :to="`/applications/${props.project.name}/${props.application.name}`"
    class="block h-full"
  >
    <Card class="flex h-full flex-col transition-colors hover:border-primary/40">
      <CardHeader>
        <CardTitle class="line-clamp-2">
          <SectionTitle :title="props.application.label">
            <StateIndicator v-bind="applicationIndicator(props.application)" show-label />
          </SectionTitle>
        </CardTitle>
      </CardHeader>
      <CardContent v-if="props.application.description || source" class="space-y-2 overflow-hidden">
        <p v-if="props.application.description" class="line-clamp-2 text-sm text-muted-foreground">
          {{ props.application.description }}
        </p>
        <p
          v-if="source"
          class="flex items-center gap-1.5 truncate font-mono text-xs text-muted-foreground"
        >
          <GitBranch v-if="props.application.type === 'git'" class="size-3.5 shrink-0" />
          <Container v-else class="size-3.5 shrink-0" />
          <span class="truncate">{{ source }}</span>
        </p>
      </CardContent>
    </Card>
  </RouterLink>
</template>

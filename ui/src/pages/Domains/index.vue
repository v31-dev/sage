<script setup lang="ts">
import { computed, ref } from 'vue'
import { Compass, ExternalLink, Search, X } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import DomainCard from '@/components/DomainCard.vue'
import PageShell from '@/components/PageShell.vue'
import PageState from '@/components/PageState.vue'
import { useWatchedState } from '@/composables/useWatchedState'
import { containerIndicator } from '@/lib/indicators'
import { type DomainsResponse, fetchDomains } from '@/services/api'
import { useAppStore } from '@/stores/app'

type NamespaceFilter = 'all' | 'public' | 'internal'

const appStore = useAppStore()
const search = ref('')
const namespaceFilter = ref<NamespaceFilter>('all')

const {
  data,
  loading: isLoading,
  error,
  refresh: load,
} = useWatchedState<DomainsResponse>({
  topic: 'domains',
  load: fetchDomains,
  errorMessage: 'Failed to load domains',
})

const state = computed<DomainsResponse>(() => data.value ?? { domains: [], containers: [] })

const hasActiveFilter = computed(
  () => search.value.trim().length > 0 || namespaceFilter.value !== 'all'
)

const filteredDomains = computed(() => {
  const q = search.value.trim().toLowerCase()
  return state.value.domains.filter(domain => {
    if (namespaceFilter.value === 'public' && domain.type !== 'public') return false
    if (namespaceFilter.value === 'internal' && domain.type === 'public') return false
    if (!q) return true
    return [
      domain.host,
      domain.address,
      domain.service,
      domain.pool,
      domain.worker,
      domain.container.application.name,
      domain.container.application.label,
      domain.container.application.project.name,
      domain.container.application.project.label,
    ].some(field => (field ?? '').toLowerCase().includes(q))
  })
})

function resetFilters() {
  search.value = ''
  namespaceFilter.value = 'all'
}

// A group per namespace and service: Public's first, and in each namespace the domains without a service last.
const groups = computed(() =>
  [
    {
      title: 'Public',
      discovery: 'discovery',
      domains: filteredDomains.value.filter(domain => domain.type === 'public'),
    },
    {
      title: 'Internal',
      discovery: 'discovery.int',
      domains: filteredDomains.value.filter(domain => domain.type !== 'public'),
    },
  ].flatMap(namespace =>
    [...new Set(namespace.domains.map(domain => domain.service))]
      .sort((a, b) => (a === null ? 1 : b === null ? -1 : a.localeCompare(b)))
      .map(service => ({
        key: `${namespace.title}/${service ?? ''}`,
        namespace: namespace.title,
        service,
        discoveryUrl:
          service && appStore.info?.domain
            ? `https://${namespace.discovery}.${appStore.info.domain}/?service=${encodeURIComponent(service)}`
            : null,
        domains: namespace.domains.filter(domain => domain.service === service),
      }))
  )
)

// Each linked container's state, from the containers the page holds.
const indicators = computed(() =>
  Object.fromEntries(
    state.value.containers.map(container => [
      container.id,
      containerIndicator(container.view.headline, container.view.reason),
    ])
  )
)
</script>

<template>
  <PageShell>
    <PageState v-if="isLoading" kind="loading" title="Loading domains..." />

    <PageState v-else-if="error" kind="error" title="Failed to load domains" :description="error" />

    <PageState
      v-else-if="state.domains.length === 0"
      kind="empty"
      title="No domains"
      description="Add one on a container's card, on its application's page."
    />

    <div v-else class="space-y-6">
      <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div class="relative w-full sm:max-w-xs">
          <Search
            class="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            v-model="search"
            type="search"
            placeholder="Filter domains, apps, workers..."
            aria-label="Filter domains"
            class="pl-8 pr-8"
            data-domains-search
          />
          <button
            v-if="search"
            type="button"
            aria-label="Clear search"
            class="absolute top-1/2 right-2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
            @click="search = ''"
          >
            <X class="size-3.5" />
          </button>
        </div>

        <div class="flex items-center gap-1 rounded-md border p-1 text-xs" data-namespace-filter>
          <button
            v-for="option in [
              { value: 'all', label: 'All' },
              { value: 'public', label: 'Public' },
              { value: 'internal', label: 'Internal' },
            ] as const"
            :key="option.value"
            type="button"
            :data-namespace="option.value"
            :class="[
              'rounded px-2.5 py-1 font-medium transition-colors',
              namespaceFilter === option.value
                ? 'bg-primary text-primary-foreground'
                : 'text-muted-foreground hover:bg-muted hover:text-foreground',
            ]"
            @click="namespaceFilter = option.value"
          >
            {{ option.label }}
          </button>
        </div>
      </div>

      <PageState
        v-if="groups.length === 0 && hasActiveFilter"
        kind="empty"
        title="No matching domains"
        description="Try adjusting your search or namespace filter."
        action-label="Clear filters"
        @action="resetFilters"
      />

      <Card v-for="group in groups" v-else :key="group.key" data-group>
        <CardHeader>
          <CardTitle>
            {{ group.namespace }} ·
            {{ group.service ? `Service ${group.service}` : 'No service' }}
          </CardTitle>
          <CardDescription v-if="!group.service">Not listed at discovery</CardDescription>
          <CardAction v-if="group.discoveryUrl">
            <Button
              as="a"
              :href="group.discoveryUrl"
              target="_blank"
              rel="noopener noreferrer"
              variant="outline"
              size="sm"
              data-discovery
            >
              <Compass />
              Discovery
              <ExternalLink />
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          <DomainCard
            v-for="domain in group.domains"
            :key="domain.id"
            :domain="domain"
            :container-indicator="indicators[domain.container.id]"
            :reload="load"
          />
        </CardContent>
      </Card>
    </div>
  </PageShell>
</template>

<script setup lang="ts">
import type { Component } from 'vue'
import { RouterLink, useRoute, useRouter, type RouteLocationRaw } from 'vue-router'
import { Badge } from '@/components/ui/badge'
import StateIndicator from '@/components/StateIndicator.vue'
import type { Indicator } from '@/services/api'

export interface ResourceNavItem {
  label: string
  to: RouteLocationRaw
  icon?: Component
  indicator?: Indicator
  badge?: string | number
  exact?: boolean
}

const props = withDefaults(
  defineProps<{
    items: ResourceNavItem[]
    label?: string
  }>(),
  {
    label: 'Resource navigation',
  }
)

const route = useRoute()
const router = useRouter()

function isActive(item: ResourceNavItem): boolean {
  const target = router.resolve(item.to).path
  if (item.exact) return route.path === target
  return route.path === target || route.path.startsWith(`${target}/`)
}
</script>

<template>
  <nav
    :aria-label="props.label"
    class="flex items-center gap-1 overflow-x-auto border-b border-border"
    data-resource-nav
  >
    <RouterLink
      v-for="item in props.items"
      :key="item.label"
      :to="item.to"
      :aria-current="isActive(item) ? 'page' : undefined"
      :class="[
        'inline-flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-sm font-medium transition-colors',
        isActive(item)
          ? 'border-primary text-foreground'
          : 'border-transparent text-muted-foreground hover:border-border hover:text-foreground',
      ]"
    >
      <component :is="item.icon" v-if="item.icon" class="size-4 shrink-0" />
      <span>{{ item.label }}</span>
      <StateIndicator v-if="item.indicator" v-bind="item.indicator" />
      <Badge v-if="item.badge !== undefined" variant="secondary" class="px-1.5 py-0 text-[11px]">
        {{ item.badge }}
      </Badge>
    </RouterLink>
  </nav>
</template>

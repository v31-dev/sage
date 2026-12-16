<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from '@/components/ui/breadcrumb'
import { Separator } from '@/components/ui/separator'
import { SidebarTrigger } from '@/components/ui/sidebar'
import NotificationsList from './NotificationsList.vue'
import { resolveBreadcrumbs } from '@/router'

const route = useRoute()

const breadcrumbs = computed(() => resolveBreadcrumbs(route))
// The page's one level-one heading, for screen readers: the breadcrumbs show it to everyone else.
const pageHeading = computed(() => breadcrumbs.value[breadcrumbs.value.length - 1]?.label ?? '')
</script>

<template>
  <header
    class="flex h-10 sticky top-0 z-40 shrink-0 items-center border-b border-border bg-background/95 px-4"
  >
    <div class="flex min-w-0 flex-1 items-center gap-2">
      <h1 class="sr-only">{{ pageHeading }}</h1>
      <SidebarTrigger class="-ml-1" />
      <Separator orientation="vertical" class="mr-2 data-[orientation=vertical]:h-4" />
      <Breadcrumb class="min-w-0">
        <BreadcrumbList class="flex-nowrap overflow-hidden">
          <template v-for="(crumb, index) in breadcrumbs" :key="`${index}-${crumb.label}`">
            <!-- A phone shows the parent and the page only. -->
            <BreadcrumbSeparator
              v-if="index > 0"
              class="shrink-0"
              :class="index < breadcrumbs.length - 1 && 'max-md:hidden'"
            />
            <BreadcrumbItem
              class="min-w-0"
              :class="index < breadcrumbs.length - 2 && 'max-md:hidden'"
            >
              <BreadcrumbPage v-if="index === breadcrumbs.length - 1" class="truncate">
                {{ crumb.label }}
              </BreadcrumbPage>
              <BreadcrumbLink v-else-if="crumb.to" as-child class="truncate">
                <RouterLink :to="crumb.to">{{ crumb.label }}</RouterLink>
              </BreadcrumbLink>
              <span v-else class="truncate text-muted-foreground">{{ crumb.label }}</span>
            </BreadcrumbItem>
          </template>
        </BreadcrumbList>
      </Breadcrumb>
    </div>
    <div class="ml-auto flex shrink-0 items-center">
      <NotificationsList />
    </div>
  </header>
</template>

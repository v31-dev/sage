<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useColorMode } from '@vueuse/core'
import { Moon, Sun } from '@lucide/vue'
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from '@/components/ui/breadcrumb'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { SidebarTrigger } from '@/components/ui/sidebar'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import NotificationsList from './NotificationsList.vue'
import { resolveBreadcrumbs } from '@/router'

const route = useRoute()
const mode = useColorMode()

const breadcrumbs = computed(() => resolveBreadcrumbs(route))
// The page's one level-one heading, for screen readers: the breadcrumbs show it to everyone else.
const pageHeading = computed(() => breadcrumbs.value[breadcrumbs.value.length - 1]?.label ?? '')
const themeToggleLabel = computed(() =>
  mode.value === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'
)

function toggleTheme() {
  mode.value = mode.value === 'light' ? 'dark' : 'light'
}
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
    <div class="ml-auto flex shrink-0 items-center gap-2">
      <NotificationsList />
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger as-child>
            <Button variant="ghost" size="icon" :aria-label="themeToggleLabel" @click="toggleTheme">
              <Moon
                class="h-[1rem] w-[1rem] rotate-0 scale-100 transition-all dark:-rotate-90 dark:scale-0"
              />
              <Sun
                class="absolute h-[1rem] w-[1rem] rotate-90 scale-0 transition-all dark:rotate-0 dark:scale-100"
              />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{{ themeToggleLabel }}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>
  </header>
</template>

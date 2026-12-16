<script setup lang="ts">
import type { SidebarProps } from '@/components/ui/sidebar'
import { useRoute } from 'vue-router'
import { computed, watch, type Component } from 'vue'
import { useColorMode } from '@vueuse/core'
import {
  ArrowLeftRight,
  Bell,
  Boxes,
  CircleArrowUp,
  Cloud,
  CloudBackup,
  ExternalLink,
  Gauge,
  GitBranch,
  Globe,
  HardDrive,
  Home,
  ListTodo,
  Moon,
  Network,
  Server,
  Sun,
} from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarGroup,
  SidebarGroupLabel,
  useSidebar,
} from '@/components/ui/sidebar'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import StateIndicator from '@/components/StateIndicator.vue'
import ManagerLink from '@/components/layout/ManagerLink.vue'
import type { Indicator } from '@/services/api'
import { useAppStore } from '@/stores/app'

const props = withDefaults(defineProps<SidebarProps>(), {
  collapsible: 'icon',
})
const route = useRoute()
const appStore = useAppStore()
const { isMobile, setOpenMobile, state: sidebarState } = useSidebar()

interface MenuInterface {
  name: string
  path?: string
  url?: string
  icon?: Component
  indicator?: Indicator
}

interface MenuGroup {
  label?: string
  items: MenuInterface[]
}

const menu = computed<MenuGroup[]>(() => [
  {
    items: [
      {
        name: 'Home',
        path: '/',
        icon: Home,
      },
      {
        name: 'Applications',
        path: '/applications',
        icon: Boxes,
      },
      {
        name: 'Domains',
        path: '/domains',
        icon: Globe,
      },
      {
        name: 'Requests',
        path: '/requests',
        icon: ArrowLeftRight,
      },
    ],
  },
  {
    label: 'Platform',
    items: [
      {
        name: 'Workers',
        path: '/workers',
        icon: Server,
        indicator: appStore.workersIndicator,
      },
      {
        name: 'System',
        path: '/system',
        icon: Gauge,
      },
      {
        name: 'Tasks',
        path: '/tasks',
        icon: ListTodo,
      },
      {
        name: 'Backups',
        path: '/backups',
        icon: CloudBackup,
      },
    ],
  },
  {
    label: 'Settings',
    items: [
      {
        name: 'Tailscale',
        path: '/tailscale',
        icon: Network,
        indicator: appStore.sectionIndicator('tailscale'),
      },
      {
        name: 'Cloudflare',
        path: '/cloudflare',
        icon: Cloud,
        indicator: appStore.sectionIndicator('cloudflare'),
      },
      { name: 'S3', path: '/s3', icon: HardDrive, indicator: appStore.sectionIndicator('s3') },
      {
        name: 'Notifications',
        path: '/notifications',
        icon: Bell,
        indicator: appStore.sectionIndicator('notifications'),
      },
    ],
  },
])

const versionLabel = computed(() =>
  appStore.updateAvailable
    ? `Update available: v${appStore.info?.latest_version}`
    : `Sage v${appStore.info?.version}`
)

const mode = useColorMode()
const themeToggleLabel = computed(() =>
  mode.value === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'
)

function toggleTheme() {
  mode.value = mode.value === 'light' ? 'dark' : 'light'
}

function tooltip(item: MenuInterface) {
  return item.indicator ? `${item.name}: ${item.indicator.label}` : item.name
}

// Close sidebar on mobile when route changes
watch(
  () => route.path,
  () => {
    if (isMobile.value) {
      setOpenMobile(false)
    }
  }
)
</script>

<template>
  <Sidebar v-bind="props">
    <nav aria-label="Main" class="flex min-h-0 flex-1 flex-col">
      <SidebarHeader>
        <ManagerLink :name="appStore.info?.name" />
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup v-for="group in menu" :key="group.label ?? ''">
          <SidebarGroupLabel v-if="group.label">{{ group.label }}</SidebarGroupLabel>
          <SidebarMenu>
            <SidebarMenuItem v-for="child in group.items" :key="child.name">
              <SidebarMenuButton
                v-if="'path' in child"
                as-child
                :tooltip="tooltip(child)"
                :isActive="
                  route.path === child.path ||
                  (child.path !== '/' && route.path.startsWith(child.path + '/'))
                "
              >
                <RouterLink :to="child.path!">
                  <span class="relative flex">
                    <component :is="child.icon" class="size-4" />
                    <StateIndicator
                      v-if="sidebarState === 'collapsed' && child.indicator"
                      v-bind="child.indicator"
                      dot
                      class="absolute -top-0.5 -right-0.5 size-1.5"
                    />
                  </span>
                  <span>{{ child.name }}</span>
                  <StateIndicator v-if="child.indicator" v-bind="child.indicator" class="ml-auto" />
                </RouterLink>
              </SidebarMenuButton>
              <SidebarMenuButton v-else-if="'url' in child" as-child :tooltip="child.name">
                <a
                  :href="child.url"
                  :target="child.url?.startsWith('http') ? '_blank' : undefined"
                  :rel="child.url?.startsWith('http') ? 'noopener noreferrer' : undefined"
                >
                  <component :is="child.icon" />
                  <span>{{ child.name }}</span>
                  <ExternalLink v-if="child.url?.startsWith('http')" class="size-4 ml-auto" />
                </a>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter>
        <!-- The version opens the Upgrade page. Collapsed to icons, only an available update shows, as its icon. -->
        <div
          class="flex items-center justify-between gap-2 pl-2 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:pl-0"
          :class="!appStore.updateAvailable && 'group-data-[collapsible=icon]:hidden'"
          data-sidebar-about
        >
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger as-child>
                <RouterLink
                  to="/upgrade"
                  :aria-label="versionLabel"
                  class="inline-flex items-center"
                  data-version
                >
                  <Badge v-if="appStore.updateAvailable">
                    <CircleArrowUp />
                    <span class="group-data-[collapsible=icon]:hidden">
                      v{{ appStore.info?.latest_version }}
                    </span>
                  </Badge>
                  <span
                    v-else
                    class="text-xs text-muted-foreground transition-colors hover:text-foreground"
                  >
                    v{{ appStore.info?.version }}
                  </span>
                </RouterLink>
              </TooltipTrigger>
              <TooltipContent>{{ versionLabel }}</TooltipContent>
            </Tooltip>
            <div class="flex items-center group-data-[collapsible=icon]:hidden" data-sidebar-links>
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button as-child variant="ghost" size="icon-sm" class="text-muted-foreground">
                    <a
                      href="https://github.com/v31-dev/sage"
                      target="_blank"
                      rel="noopener noreferrer"
                      aria-label="Sage on GitHub"
                    >
                      <GitBranch />
                    </a>
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Sage on GitHub</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    class="text-muted-foreground"
                    :aria-label="themeToggleLabel"
                    @click="toggleTheme"
                  >
                    <Moon class="rotate-0 scale-100 transition-all dark:-rotate-90 dark:scale-0" />
                    <Sun
                      class="absolute rotate-90 scale-0 transition-all dark:rotate-0 dark:scale-100"
                    />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{{ themeToggleLabel }}</TooltipContent>
              </Tooltip>
            </div>
          </TooltipProvider>
        </div>
      </SidebarFooter>
    </nav>
  </Sidebar>
</template>

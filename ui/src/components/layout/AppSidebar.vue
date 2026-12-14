<script setup lang="ts">
import type { SidebarProps } from '@/components/ui/sidebar'
import { useRoute } from 'vue-router'
import { computed, watch, type Component } from 'vue'
import {
  ArrowLeftRight,
  Bell,
  Boxes,
  Building,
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
  Network,
  Server,
} from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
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
import StateIndicator from '@/components/StateIndicator.vue'
import SocketStatus from '@/components/layout/SocketStatus.vue'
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
        <RouterLink
          to="/"
          class="flex items-center gap-2 rounded-md px-2 py-1.5 transition-colors hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
        >
          <span class="relative shrink-0">
            <Building class="size-5" />
            <span class="absolute -right-1 -top-1">
              <SocketStatus />
            </span>
          </span>
          <div class="grid flex-1 text-left text-sm leading-tight">
            <span class="truncate font-semibold">
              {{ appStore.info?.name }}
            </span>
          </div>
        </RouterLink>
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
        <!-- The version opens the Upgrade page; collapsed to icons, it shows as the upgrade icon. -->
        <div
          class="flex items-center justify-between gap-2 px-2 group-data-[collapsible=icon]:flex-col group-data-[collapsible=icon]:px-0"
          data-sidebar-about
        >
          <RouterLink
            to="/upgrade"
            :title="
              appStore.updateAvailable
                ? `Update available: v${appStore.info?.latest_version}`
                : `Sage v${appStore.info?.version}`
            "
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
              class="inline-flex items-center text-xs text-muted-foreground transition-colors hover:text-foreground"
            >
              <CircleArrowUp class="hidden size-4 group-data-[collapsible=icon]:block" />
              <span class="group-data-[collapsible=icon]:hidden"
                >v{{ appStore.info?.version }}</span
              >
            </span>
          </RouterLink>
          <a
            href="https://github.com/v31-dev/sage"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="Sage on GitHub"
            title="Sage on GitHub"
            class="text-muted-foreground transition-colors hover:text-foreground"
          >
            <GitBranch class="size-4" />
          </a>
        </div>
      </SidebarFooter>
    </nav>
  </Sidebar>
</template>

import {
  createRouter,
  createWebHistory,
  type RouteLocationNormalizedLoadedGeneric,
  type RouteLocationRaw,
  type RouteRecordRaw,
} from 'vue-router'
import { toast } from 'vue-sonner'

// Each page loads with its first visit, in a chunk of its own.
const Home = () => import('@/pages/Home/index.vue')
const Applications = () => import('@/pages/Applications')
const Domains = () => import('@/pages/Domains')
const System = () => import('@/pages/System.vue')
const Application = () => import('@/pages/Application')
const ApplicationBuilds = () => import('@/pages/Application/Builds.vue')
const ApplicationLogs = () => import('@/pages/Application/Logs.vue')
const ApplicationMetrics = () => import('@/pages/Application/Metrics.vue')
const CloudflareSettings = () => import('@/pages/Settings/CloudflareSettings.vue')
const NotificationsSettings = () => import('@/pages/Settings/NotificationsSettings.vue')
const S3Settings = () => import('@/pages/Settings/S3Settings.vue')
const TailscaleSettings = () => import('@/pages/Settings/TailscaleSettings.vue')
const Upgrade = () => import('@/pages/Upgrade')
const Worker = () => import('@/pages/Worker')
const Workers = () => import('@/pages/Workers')
const WorkerMetrics = () => import('@/pages/WorkerMetrics.vue')
const Requests = () => import('@/pages/Requests.vue')
const Backup = () => import('@/pages/Backup')
const Tasks = () => import('@/pages/Tasks')

export interface BreadcrumbEntry {
  label: string
  to?: RouteLocationRaw
}

type RouteLike = Pick<RouteLocationNormalizedLoadedGeneric, 'meta' | 'params' | 'path'>

declare module 'vue-router' {
  interface RouteMeta {
    title?: string | ((route: RouteLike) => string)
    breadcrumbs?: (route: RouteLike) => BreadcrumbEntry[]
  }
}

function appParentCrumbs(route: RouteLike): BreadcrumbEntry[] {
  const projectId = String(route.params.projectId ?? '')
  const appId = String(route.params.appId ?? '')
  return [
    { label: 'Applications', to: '/applications' },
    { label: projectId, to: { path: '/applications', query: { project: projectId } } },
    { label: appId, to: `/applications/${projectId}/${appId}` },
  ]
}

function settingsCrumbs(label: string): () => BreadcrumbEntry[] {
  return () => [{ label: 'Settings' }, { label }]
}

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'Home',
    component: Home,
    meta: { title: '', breadcrumbs: () => [{ label: 'Home' }] },
  },
  {
    path: '/applications',
    name: 'Applications',
    component: Applications,
    meta: { title: 'Applications', breadcrumbs: () => [{ label: 'Applications' }] },
  },
  { path: '/applications/:projectId', name: 'Project', redirect: '/applications' },
  {
    path: '/applications/:projectId/:appId',
    name: 'Application',
    component: Application,
    meta: {
      title: route => String(route.params.appId ?? 'Application'),
      breadcrumbs: route => {
        const projectId = String(route.params.projectId ?? '')
        const appId = String(route.params.appId ?? '')
        return [
          { label: 'Applications', to: '/applications' },
          { label: projectId, to: { path: '/applications', query: { project: projectId } } },
          { label: appId },
        ]
      },
    },
  },
  {
    path: '/applications/:projectId/:appId/logs',
    name: 'ApplicationLogs',
    component: ApplicationLogs,
    meta: {
      title: route => `Logs · ${String(route.params.appId ?? '')}`,
      breadcrumbs: route => [...appParentCrumbs(route), { label: 'Logs' }],
    },
  },
  {
    path: '/applications/:projectId/:appId/metrics',
    name: 'ApplicationMetrics',
    component: ApplicationMetrics,
    meta: {
      title: route => `Metrics · ${String(route.params.appId ?? '')}`,
      breadcrumbs: route => [...appParentCrumbs(route), { label: 'Metrics' }],
    },
  },
  {
    path: '/applications/:projectId/:appId/builds',
    name: 'ApplicationBuilds',
    component: ApplicationBuilds,
    meta: {
      title: route => `Builds · ${String(route.params.appId ?? '')}`,
      breadcrumbs: route => [...appParentCrumbs(route), { label: 'Builds' }],
    },
  },
  {
    path: '/domains',
    name: 'Domains',
    component: Domains,
    meta: { title: 'Domains', breadcrumbs: () => [{ label: 'Domains' }] },
  },
  {
    path: '/requests',
    name: 'Requests',
    component: Requests,
    meta: { title: 'Requests', breadcrumbs: () => [{ label: 'Requests' }] },
  },
  {
    path: '/system',
    name: 'System',
    component: System,
    meta: { title: 'System', breadcrumbs: () => [{ label: 'System' }] },
  },
  {
    path: '/tasks',
    name: 'Tasks',
    component: Tasks,
    meta: { title: 'Tasks', breadcrumbs: () => [{ label: 'Tasks' }] },
  },
  {
    path: '/workers',
    name: 'Workers',
    component: Workers,
    meta: { title: 'Workers', breadcrumbs: () => [{ label: 'Workers' }] },
  },
  {
    path: '/workers/:hostname',
    name: 'Worker',
    component: Worker,
    meta: {
      title: route => String(route.params.hostname ?? 'Worker'),
      breadcrumbs: route => [
        { label: 'Workers', to: '/workers' },
        { label: String(route.params.hostname ?? '') },
      ],
    },
  },
  {
    path: '/workers/:hostname/metrics',
    name: 'WorkerMetrics',
    component: WorkerMetrics,
    meta: {
      title: route => `Metrics · ${String(route.params.hostname ?? '')}`,
      breadcrumbs: route => {
        const hostname = String(route.params.hostname ?? '')
        return [
          { label: 'Workers', to: '/workers' },
          { label: hostname, to: `/workers/${hostname}` },
          { label: 'Metrics' },
        ]
      },
    },
  },
  {
    path: '/backups',
    name: 'Backups',
    component: Backup,
    meta: { title: 'Backups', breadcrumbs: () => [{ label: 'Backups' }] },
  },
  {
    path: '/tailscale',
    name: 'TailscaleSettings',
    component: TailscaleSettings,
    meta: { title: 'Tailscale', breadcrumbs: settingsCrumbs('Tailscale') },
  },
  {
    path: '/cloudflare',
    name: 'CloudflareSettings',
    component: CloudflareSettings,
    meta: { title: 'Cloudflare', breadcrumbs: settingsCrumbs('Cloudflare') },
  },
  {
    path: '/s3',
    name: 'S3Settings',
    component: S3Settings,
    meta: { title: 'S3', breadcrumbs: settingsCrumbs('S3') },
  },
  {
    path: '/notifications',
    name: 'NotificationsSettings',
    component: NotificationsSettings,
    meta: { title: 'Notifications', breadcrumbs: settingsCrumbs('Notifications') },
  },
  {
    path: '/upgrade',
    name: 'Upgrade',
    component: Upgrade,
    meta: { title: 'Upgrade', breadcrumbs: () => [{ label: 'Upgrade' }] },
  },
]

export function resolveBreadcrumbs(route: RouteLike): BreadcrumbEntry[] {
  if (route.meta.breadcrumbs) return route.meta.breadcrumbs(route)
  const segments = route.path.split('/').filter(Boolean)
  return segments.map((segment, index) => ({
    label: index === 0 ? segment.charAt(0).toUpperCase() + segment.slice(1) : segment,
    to: index < segments.length - 1 ? '/' + segments.slice(0, index + 1).join('/') : undefined,
  }))
}

export function resolvePageTitle(route: RouteLike): string {
  const title = route.meta.title
  if (typeof title === 'function') return title(route)
  return title ?? ''
}

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
})

// A page that can't load is most often one still open from before an upgrade, asking for a chunk the new release no
// longer has: load the page it was going to afresh, once. Failing again within a few seconds means that didn't help, so
// it says so instead of reloading again.
export const RELOADED_AT = 'sage:reloaded-at'
const RELOAD_WINDOW_MS = 10_000

router.onError((error, to) => {
  const last = Number(sessionStorage.getItem(RELOADED_AT) ?? 0)
  if (Date.now() - last > RELOAD_WINDOW_MS) {
    sessionStorage.setItem(RELOADED_AT, String(Date.now()))
    location.assign(to.fullPath)
    return
  }
  console.error('Failed to load the page:', error)
  toast.error("Couldn't load this page. Reload to get the latest version of Sage.")
})

export default router

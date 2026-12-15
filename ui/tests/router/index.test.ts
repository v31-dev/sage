import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import Application from '@/pages/Application'
import ApplicationBuilds from '@/pages/Application/Builds.vue'
import ApplicationLogs from '@/pages/Application/Logs.vue'
import ApplicationMetrics from '@/pages/Application/Metrics.vue'
import Applications from '@/pages/Applications'
import Backup from '@/pages/Backup'
import Domains from '@/pages/Domains'
import CloudflareSettings from '@/pages/Settings/CloudflareSettings.vue'
import Home from '@/pages/Home/index.vue'
import NotificationsSettings from '@/pages/Settings/NotificationsSettings.vue'
import Requests from '@/pages/Requests.vue'
import S3Settings from '@/pages/Settings/S3Settings.vue'
import System from '@/pages/System.vue'
import TailscaleSettings from '@/pages/Settings/TailscaleSettings.vue'
import Tasks from '@/pages/Tasks'
import Upgrade from '@/pages/Upgrade'
import Worker from '@/pages/Worker'
import WorkerMetrics from '@/pages/WorkerMetrics.vue'
import Workers from '@/pages/Workers'
import router, { RELOADED_AT, resolveBreadcrumbs, resolvePageTitle } from '@/router'

vi.mock('vue-sonner', () => ({ toast: { error: vi.fn() } }))

describe('the route table', () => {
  const routes = router.getRoutes()

  it('gives every route a name, and each name once', () => {
    const names = routes.map(route => route.name)

    expect(names.every(name => typeof name === 'string' && name.length > 0)).toBe(true)
    expect(new Set(names).size).toBe(names.length)
  })

  it('gives every route a component, or an address it sends on to', () => {
    for (const route of routes.filter(route => !route.redirect)) {
      expect(route.components?.default, String(route.name)).toBeTruthy()
    }
  })

  it('has no path twice', () => {
    const paths = routes.map(route => route.path)
    expect(new Set(paths).size).toBe(paths.length)
  })
})

describe('resolving an address', () => {
  it.each([
    ['/', 'Home', {}],
    ['/applications', 'Applications', {}],
    ['/applications/demo/web', 'Application', { projectId: 'demo', appId: 'web' }],
    ['/applications/demo/web/logs', 'ApplicationLogs', { projectId: 'demo', appId: 'web' }],
    ['/applications/demo/web/metrics', 'ApplicationMetrics', { projectId: 'demo', appId: 'web' }],
    ['/applications/demo/web/builds', 'ApplicationBuilds', { projectId: 'demo', appId: 'web' }],
    ['/workers', 'Workers', {}],
    ['/workers/w1', 'Worker', { hostname: 'w1' }],
    ['/workers/w1/metrics', 'WorkerMetrics', { hostname: 'w1' }],
    ['/backups', 'Backups', {}],
    ['/tasks', 'Tasks', {}],
    ['/system', 'System', {}],
    ['/domains', 'Domains', {}],
    ['/requests', 'Requests', {}],
    ['/tailscale', 'TailscaleSettings', {}],
    ['/cloudflare', 'CloudflareSettings', {}],
    ['/s3', 'S3Settings', {}],
    ['/notifications', 'NotificationsSettings', {}],
    ['/upgrade', 'Upgrade', {}],
  ])('%s is the page %s', (path, name, params) => {
    const resolved = router.resolve(path)

    expect(resolved.name).toBe(name)
    expect(resolved.params).toEqual(params)
  })

  it.each([
    ['Home', Home],
    ['Applications', Applications],
    ['Application', Application],
    ['ApplicationLogs', ApplicationLogs],
    ['ApplicationMetrics', ApplicationMetrics],
    ['ApplicationBuilds', ApplicationBuilds],
    ['Domains', Domains],
    ['Requests', Requests],
    ['System', System],
    ['Tasks', Tasks],
    ['Workers', Workers],
    ['Worker', Worker],
    ['WorkerMetrics', WorkerMetrics],
    ['Backups', Backup],
    ['TailscaleSettings', TailscaleSettings],
    ['CloudflareSettings', CloudflareSettings],
    ['S3Settings', S3Settings],
    ['NotificationsSettings', NotificationsSettings],
    ['Upgrade', Upgrade],
  ])('loads the page of its own for the route %s', async (name, page) => {
    const load = router.getRoutes().find(route => route.name === name)?.components?.default as
      (() => Promise<{ default: unknown }>) | undefined
    expect(typeof load).toBe('function')
    expect((await load!()).default).toBe(page)
  })

  it('has a route for each of those pages and no other', () => {
    expect(router.getRoutes().filter(route => !route.redirect)).toHaveLength(19)
  })

  it('sends the address of a project on to the overview', async () => {
    await router.push('/applications/demo')

    expect(router.currentRoute.value.name).toBe('Applications')
  })

  it('does not mistake a longer address for a shorter page', () => {
    expect(router.resolve('/applications/demo/web/logs').name).not.toBe('Application')
    expect(router.resolve('/workers/w1/metrics').name).not.toBe('Worker')
  })

  it('matches nothing for an address that is not a page', () => {
    expect(router.resolve('/no/such/page').matched).toHaveLength(0)
    expect(router.resolve('/applications/demo/web/logs/extra').matched).toHaveLength(0)
  })

  it('builds the address of a page from its name and parameters', () => {
    expect(
      router.resolve({ name: 'Application', params: { projectId: 'demo', appId: 'web' } }).path
    ).toBe('/applications/demo/web')
    expect(router.resolve({ name: 'WorkerMetrics', params: { hostname: 'w1' } }).path).toBe(
      '/workers/w1/metrics'
    )
  })
})

describe('breadcrumbs and page titles', () => {
  it('resolves structured breadcrumbs for root, resource sub-pages, and settings', () => {
    expect(resolveBreadcrumbs(router.resolve('/'))).toEqual([{ label: 'Home' }])
    expect(resolveBreadcrumbs(router.resolve('/s3'))).toEqual([
      { label: 'Settings' },
      { label: 'S3' },
    ])
    expect(resolveBreadcrumbs(router.resolve('/upgrade'))).toEqual([{ label: 'Upgrade' }])
    expect(resolveBreadcrumbs(router.resolve('/applications/demo/web/builds'))).toEqual([
      { label: 'Applications', to: '/applications' },
      { label: 'demo', to: { path: '/applications', query: { project: 'demo' } } },
      { label: 'web', to: '/applications/demo/web' },
      { label: 'Builds' },
    ])
    expect(resolveBreadcrumbs(router.resolve('/workers/w1/metrics'))).toEqual([
      { label: 'Workers', to: '/workers' },
      { label: 'w1', to: '/workers/w1' },
      { label: 'Metrics' },
    ])
  })

  it('resolves concise page titles for browser tabs', () => {
    expect(resolvePageTitle(router.resolve('/'))).toBe('')
    expect(resolvePageTitle(router.resolve('/workers'))).toBe('Workers')
    expect(resolvePageTitle(router.resolve('/applications/demo/web'))).toBe('web')
    expect(resolvePageTitle(router.resolve('/applications/demo/web/builds'))).toBe('Builds · web')
    expect(resolvePageTitle(router.resolve('/workers/w1/metrics'))).toBe('Metrics · w1')
    expect(resolvePageTitle(router.resolve('/cloudflare'))).toBe('Cloudflare')
  })
})

describe('a page that cannot load', () => {
  let removeRoute: () => void

  // A page whose chunk is gone, as after an upgrade.
  beforeEach(() => {
    removeRoute = router.addRoute({
      path: '/stale',
      name: 'Stale',
      component: () => Promise.reject(new TypeError('Failed to fetch dynamically imported module')),
    })
  })

  afterEach(() => {
    removeRoute()
    sessionStorage.clear()
    vi.useRealTimers()
  })

  async function visit(path: string) {
    const assign = vi.spyOn(window.location, 'assign').mockImplementation(() => {})
    vi.spyOn(console, 'error').mockImplementation(() => {})
    await router.push(path).catch(() => {})
    return assign
  }

  it('loads the page it was going to afresh, once', async () => {
    vi.useFakeTimers({ now: new Date('2026-12-14T10:00:00Z'), toFake: ['Date'] })

    const assign = await visit('/stale?tab=1')

    expect(assign).toHaveBeenCalledExactlyOnceWith('/stale?tab=1')
    expect(sessionStorage.getItem(RELOADED_AT)).toBe(String(Date.now()))
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('says so instead of reloading again when it fails again within seconds', async () => {
    vi.useFakeTimers({ now: new Date('2026-12-14T10:00:05Z'), toFake: ['Date'] })
    sessionStorage.setItem(RELOADED_AT, String(Date.parse('2026-12-14T10:00:00Z')))

    const assign = await visit('/stale')

    expect(assign).not.toHaveBeenCalled()
    expect(toast.error).toHaveBeenCalledWith(
      "Couldn't load this page. Reload to get the latest version of Sage."
    )
  })

  it('loads afresh again once the earlier reload is long past', async () => {
    vi.useFakeTimers({ now: new Date('2026-12-14T11:00:00Z'), toFake: ['Date'] })
    sessionStorage.setItem(RELOADED_AT, String(Date.parse('2026-12-14T10:00:00Z')))

    const assign = await visit('/stale')

    expect(assign).toHaveBeenCalledExactlyOnceWith('/stale')
  })
})

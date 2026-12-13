import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import ResourceNav, { type ResourceNavItem } from '@/components/ResourceNav.vue'

async function mountNav(path: string, items: ResourceNavItem[]) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/applications/:p/:a', component: { template: '<div />' } },
      { path: '/applications/:p/:a/builds', component: { template: '<div />' } },
      { path: '/applications/:p/:a/logs', component: { template: '<div />' } },
    ],
  })
  await router.push(path)
  await router.isReady()
  return mount(ResourceNav, {
    props: { items },
    global: { plugins: [router] },
  })
}

describe('ResourceNav', () => {
  const items: ResourceNavItem[] = [
    { label: 'Overview', to: '/applications/demo/web', exact: true },
    {
      label: 'Builds',
      to: '/applications/demo/web/builds',
      indicator: { state: 'busy', label: 'Building' },
    },
    { label: 'Logs', to: '/applications/demo/web/logs', badge: 3 },
  ]

  it('marks only the active route with aria-current="page"', async () => {
    const wrapper = await mountNav('/applications/demo/web', items)
    const links = wrapper.findAll('a')
    expect(links).toHaveLength(3)
    expect(links[0]!.attributes('aria-current')).toBe('page')
    expect(links[1]!.attributes('aria-current')).toBeUndefined()
    expect(links[2]!.attributes('aria-current')).toBeUndefined()
  })

  it('activates sub-routes cleanly without keeping exact overview active', async () => {
    const wrapper = await mountNav('/applications/demo/web/builds', items)
    const links = wrapper.findAll('a')
    expect(links[0]!.attributes('aria-current')).toBeUndefined()
    expect(links[1]!.attributes('aria-current')).toBe('page')
    expect(links[1]!.text()).toContain('Builds')
    expect(links[2]!.text()).toContain('3')
  })
})

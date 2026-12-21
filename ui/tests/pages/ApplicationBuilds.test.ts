import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import ApplicationBuilds from '@/pages/Application/Builds.vue'
import type { ApplicationBuildsResponse, Build } from '@/services/api'

const apiMocks = vi.hoisted(() => ({
  fetchApplicationBuilds: vi.fn(),
  cancelBuild: vi.fn(),
}))

const updatesMocks = vi.hoisted(() => ({
  watchState: vi.fn(),
}))

vi.mock('@/services/api', async () => {
  const actual = await vi.importActual<typeof import('@/services/api')>('@/services/api')
  return { ...actual, ...apiMocks }
})

vi.mock('@/lib/updates', () => updatesMocks)

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))

const application = {
  id: 7,
  name: 'web',
  label: 'Web',
  project: { name: 'demo', label: 'Demo' },
}

const SHA = 'a'.repeat(40)
const DIGEST = `sha256:${'b'.repeat(64)}`

function build(overrides: Partial<Build> = {}): Build {
  return {
    task_id: 'b1',
    status: 'succeeded',
    worker: 'w1',
    ref: 'main',
    sha: SHA,
    commit_url: `https://github.com/user/web/commit/${SHA}`,
    digest: DIGEST,
    reason: null,
    queued_at: null,
    started_at: '2026-12-13T10:00:00Z',
    finished_at: '2026-12-13T10:01:05Z',
    deploys: [],
    deployed_on: [],
    ...overrides,
  }
}

let push: ((next: ApplicationBuildsResponse) => void) | undefined
let onError: (() => void) | undefined

function setupWatch(response: ApplicationBuildsResponse) {
  apiMocks.fetchApplicationBuilds.mockResolvedValue(response)
  updatesMocks.watchState.mockImplementation((_topic, load, show, notFound) => {
    push = show
    onError = notFound
    return { first: load().then(show), stop: vi.fn() }
  })
}

async function mountPage(path = '/applications/demo/web/builds') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/applications', component: { template: '<div />' } },
      { path: '/applications/:projectId/:appId/builds', component: ApplicationBuilds },
      { path: '/workers/:hostname', component: { template: '<div />' } },
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(ApplicationBuilds, {
    global: {
      plugins: [router],
      stubs: {
        TaskLogs: {
          props: { taskId: String, compact: Boolean },
          template: '<div data-task-logs :data-task-id="taskId" :data-compact="String(compact)" />',
        },
      },
    },
  })
  return { router, wrapper }
}

const cancelButton = '[data-build-card] [data-slot=card-action] button'
const confirmCancel = () =>
  [...document.querySelectorAll<HTMLButtonElement>('[role=dialog] button')].find(
    button => button.textContent?.trim() === 'Cancel build'
  )

describe('ApplicationBuilds', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    push = undefined
    onError = undefined
  })

  it('shows the master-detail build list, latest build commit link, deployed badge, digest, and compact inline logs', async () => {
    setupWatch({
      application,
      active: [],
      finished: [
        build({ task_id: 'b2', deployed_on: ['w1'] }),
        build({ task_id: 'b1', status: 'failed', reason: 'boom' }),
      ],
    })
    const { router, wrapper } = await mountPage()
    await flushPromises()

    expect(updatesMocks.watchState.mock.calls.map(call => call[0])).toContain('builds:demo/web')
    expect(wrapper.findAll('[data-build-item]')).toHaveLength(2)
    expect(wrapper.get('[data-build-item="b2"]').find('[data-deployed-badge]').exists()).toBe(true)
    expect(wrapper.get('[data-build-item="b1"]').element.tagName).toBe('A')
    expect(wrapper.get('[data-build-item="b1"]').attributes('href')).toBe(
      '/applications/demo/web/builds?build=b1'
    )
    expect(wrapper.get('[data-deployed-on]').text()).toBe('Deployed on w1')
    expect(wrapper.find('[data-build-id]').text()).toContain('b2')
    const commitLink = wrapper.find('[data-commit] a')
    expect(commitLink.attributes('href')).toBe(`https://github.com/user/web/commit/${SHA}`)
    expect(commitLink.text()).toContain(`main · ${SHA.slice(0, 7)}`)
    expect(wrapper.find('[data-digest]').text()).toContain('b'.repeat(12))
    expect(wrapper.find('[data-task-logs]').attributes('data-task-id')).toBe('b2')
    expect(wrapper.find('[data-task-logs]').attributes('data-compact')).toBe('true')
    expect(wrapper.find(cancelButton).exists()).toBe(false)

    await wrapper.get('[data-build-item="b1"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-build-id]').text()).toContain('b1')
    expect(wrapper.find('[data-reason]').text()).toBe('boom')
    expect(router.currentRoute.value.query).toEqual({ build: 'b1' })
  })

  it('pre-selects the build named by the query parameter and warns when it is missing', async () => {
    setupWatch({
      application,
      active: [],
      finished: [
        build({ task_id: 'b2' }),
        build({ task_id: 'b1', status: 'failed', reason: 'boom', digest: null }),
      ],
    })
    const { wrapper } = await mountPage('/applications/demo/web/builds?build=b1')
    await flushPromises()

    expect(wrapper.find('[data-build-id]').text()).toContain('b1')
    expect(wrapper.find('[data-reason]').text()).toBe('boom')
    expect(wrapper.find('[data-task-logs]').attributes('data-task-id')).toBe('b1')
    expect(wrapper.find('[data-build-missing]').exists()).toBe(false)

    const { wrapper: missing } = await mountPage('/applications/demo/web/builds?build=gone')
    await flushPromises()
    expect(missing.find('[data-build-missing]').exists()).toBe(true)
    expect(missing.find('[data-build-id]').text()).toContain('b2')
  })

  it('closes the confirmation when a replacement becomes selected', async () => {
    setupWatch({ application, active: [build({ status: 'queued' })], finished: [] })
    const { wrapper } = await mountPage()
    await flushPromises()
    await wrapper.get(cancelButton).trigger('click')
    await flushPromises()
    expect(confirmCancel()).toBeDefined()
    push?.({ application, active: [build({ status: 'queued' })], finished: [] })
    await flushPromises()
    expect(confirmCancel()).toBeDefined()
    push?.({ application, active: [build({ task_id: 'b2', status: 'queued' })], finished: [] })
    await flushPromises()
    expect(confirmCancel()).toBeUndefined()
    expect(wrapper.get(cancelButton).text()).toBe('Cancel')
    expect(apiMocks.cancelBuild).not.toHaveBeenCalled()
  })

  it.each(['removed', 'cancelling'])(
    'keeps the replacement active after a late %s result',
    async outcome => {
      let finish!: (result: { outcome: string }) => void
      apiMocks.cancelBuild.mockReturnValueOnce(new Promise(resolve => (finish = resolve)))
      setupWatch({
        application,
        active: [build({ status: outcome === 'removed' ? 'queued' : 'running' })],
        finished: [],
      })
      const { wrapper } = await mountPage()
      await flushPromises()
      await wrapper.get(cancelButton).trigger('click')
      await flushPromises()
      confirmCancel()!.click()
      expect(apiMocks.cancelBuild).toHaveBeenCalledWith('demo', 'web', 'b1')
      push?.({ application, active: [build({ task_id: 'b2', status: 'queued' })], finished: [] })
      await flushPromises()
      finish({ outcome })
      await flushPromises()
      expect(wrapper.get('[data-build-id]').text()).toContain('b2')
      expect(wrapper.get(cancelButton).text()).toBe('Cancel')
    }
  )

  it('cancels a queued build immediately and shows cancelling for a running build', async () => {
    const queued = build({
      task_id: 'b3',
      status: 'queued',
      ref: null,
      sha: null,
      commit_url: null,
      digest: null,
      queued_at: '2026-12-13T10:02:00Z',
      started_at: null,
      finished_at: null,
      deploys: [{ task_id: 'd1', worker: 'w1' }],
    })
    const running = build({
      task_id: 'b2',
      status: 'running',
      digest: null,
      finished_at: null,
    })
    setupWatch({ application, active: [queued, running], finished: [] })
    const { wrapper } = await mountPage()
    await flushPromises()

    expect(wrapper.find('[data-build-id]').text()).toContain('b3')
    expect(wrapper.find('[data-deploys]').text()).toContain('w1')

    apiMocks.cancelBuild.mockResolvedValueOnce({ outcome: 'removed' })
    await wrapper.get(cancelButton).trigger('click')
    await flushPromises()
    confirmCancel()!.click()
    await flushPromises()
    expect(apiMocks.cancelBuild).toHaveBeenLastCalledWith('demo', 'web', 'b3')
    expect(wrapper.find('[data-build-id]').text()).toContain('b2')

    apiMocks.cancelBuild.mockResolvedValueOnce({ outcome: 'cancelling' })
    await wrapper.get(cancelButton).trigger('click')
    await flushPromises()
    confirmCancel()!.click()
    await flushPromises()
    expect(apiMocks.cancelBuild).toHaveBeenLastCalledWith('demo', 'web', 'b2')
    expect(wrapper.find(cancelButton).exists()).toBe(false)
    expect(wrapper.text()).toContain('Cancelling')

    push?.({
      application,
      active: [],
      finished: [build({ task_id: 'b2', status: 'cancelled', digest: null })],
    })
    await flushPromises()
    expect(wrapper.text()).toContain('Cancelled')
  })

  it('shows empty and not-found states', async () => {
    setupWatch({ application, active: [], finished: [] })
    const { wrapper } = await mountPage()
    await flushPromises()
    expect(wrapper.text()).toContain('No builds yet')

    onError?.()
    await flushPromises()
    expect(wrapper.text()).toContain('Application not found')
  })

  it('marks the builds that came while the page was open until each is chosen', async () => {
    setupWatch({ application, active: [], finished: [build({ task_id: 'b1' })] })
    const { wrapper } = await mountPage()
    await flushPromises()
    const marked = () =>
      wrapper
        .findAll('[data-build-item]')
        .filter(item => item.find('[data-new-mark]').exists())
        .map(item => item.attributes('data-build-item'))
    expect(marked()).toEqual([])

    push?.({
      application,
      active: [build({ task_id: 'b2', status: 'queued', started_at: null, finished_at: null })],
      finished: [build({ task_id: 'b1' })],
    })
    await flushPromises()
    expect(wrapper.find('[data-build-id]').text()).toContain('b1')
    expect(marked()).toEqual(['b2'])
    expect(wrapper.find('[data-build-select] [data-new-dot]').exists()).toBe(true)

    push?.({
      application,
      active: [],
      finished: [build({ task_id: 'b2', deployed_on: ['w1'] }), build({ task_id: 'b1' })],
    })
    await flushPromises()
    expect(marked()).toEqual(['b2'])
    expect(wrapper.get('[data-build-item="b2"]').find('[data-deployed-badge]').exists()).toBe(true)

    await wrapper.get('[data-build-item="b2"]').trigger('click')
    await flushPromises()
    expect(marked()).toEqual([])
    expect(wrapper.find('[data-new-dot]').exists()).toBe(false)
  })
})

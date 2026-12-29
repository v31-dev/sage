import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import ApplicationHeader from '@/pages/Application/ApplicationHeader.vue'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import IconButton from '@/components/IconButton.vue'
import {
  deleteApplication,
  cancelBuild,
  type Application,
  type Build,
  type HealthCheck,
} from '@/services/api'
import { setS3State } from '../helpers/app'

vi.mock('vue-router', async () => {
  const actual = await vi.importActual<typeof import('vue-router')>('vue-router')
  return { ...actual, useRouter: () => ({ push: vi.fn() }) }
})
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  deleteApplication: vi.fn(),
  cancelBuild: vi.fn(async () => ({ outcome: 'cancelling' })),
}))

// The fields the header shows; the rest of an application is left out.
const application = (containerCount: number, healthCheck: HealthCheck | null = null) =>
  ({
    health_check: healthCheck,
    name: 'web',
    label: 'Web',
    type: 'docker',
    image: 'nginx',
    container_count: containerCount,
    active_count: 0,
    emergency_mode: false,
    project: { name: 'demo', label: 'Demo' },
    containers: [],
    volumes: [],
  }) as unknown as Application

const linkStub = { props: ['to'], template: '<a :href="to"><slot /></a>' }

function mountHeader(containerCount: number) {
  return mount(ApplicationHeader, {
    props: { application: application(containerCount), loadApplication: async () => {} },
    global: {
      stubs: {
        DeployApplicationButton: true,
        StopApplicationButton: true,
        EditApplicationButton: true,
        RouterLink: linkStub,
      },
    },
  })
}

function deleteButton(containerCount: number) {
  return mountHeader(containerCount).get('button[aria-label="Delete"]')
}

function deleteTooltip(containerCount: number) {
  return mountHeader(containerCount)
    .findAllComponents(IconButton)
    .find(button => button.props('label') === 'Delete')!
    .props('tooltip')
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(cancelBuild).mockClear()
})

it('allows deleting only an application with no containers, and says why', () => {
  expect(deleteButton(1).attributes('disabled')).toBeDefined()
  expect(deleteButton(0).attributes('disabled')).toBeUndefined()
  expect(deleteTooltip(1)).toBe("An application with containers can't be deleted.")
  expect(deleteTooltip(0)).toBeUndefined()
})

it('scopes the application deletion prompt to the configured S3 store when present, and notes archives stay untouched otherwise', async () => {
  setS3State('not_configured')
  const wrapper = mountHeader(0)
  const confirm = () => wrapper.getComponent(ConfirmationButton)

  expect(confirm().props('body')).toContain('No S3 store is configured')
  expect(confirm().props('body')).not.toContain('all their backups')

  setS3State('ok')
  await flushPromises()
  expect(confirm().props('body')).toContain('configured S3 store')
  expect(confirm().props('body')).not.toContain('all their backups')
})

it('blocks an open deletion when the application gains a container', async () => {
  const wrapper = mountHeader(0)
  await wrapper.get('button[aria-label="Delete"]').trigger('click')
  await flushPromises()
  await wrapper.setProps({ application: application(1) })
  const dialog = document.body.querySelector('[role=dialog]')!
  expect(dialog.textContent).toContain("An application with containers can't be deleted.")
  const confirm = [...dialog.querySelectorAll('button')].find(
    button => button.textContent?.trim() === 'Delete'
  )!
  expect(confirm.disabled).toBe(true)
  confirm.click()
  expect(deleteApplication).not.toHaveBeenCalled()
  await wrapper.setProps({ application: application(0) })
  expect(confirm.disabled).toBe(false)
  expect(dialog.textContent).not.toContain("An application with containers can't be deleted.")
})

it("shows the header's Edit, Delete and more actions as icons", () => {
  const wrapper = mount(ApplicationHeader, {
    props: { application: application(0), loadApplication: async () => {} },
    global: {
      stubs: { DeployApplicationButton: true, StopApplicationButton: true, RouterLink: linkStub },
    },
  })

  expect(
    wrapper
      .get('[data-slot=card-action]')
      .findAll('button')
      .map(button => [button.text(), button.attributes('aria-label')])
  ).toEqual([
    ['', 'Edit'],
    ['', 'Delete'],
    ['', 'More actions'],
  ])
})

it('links to Logs and Metrics, and to Builds for Git applications', () => {
  const footerLinks = (overrides: Partial<Application> = {}) =>
    mount(ApplicationHeader, {
      props: { application: { ...application(0), ...overrides }, loadApplication: async () => {} },
      global: {
        stubs: {
          DeployApplicationButton: true,
          StopApplicationButton: true,
          EditApplicationButton: true,
          RouterLink: linkStub,
        },
      },
    })
      .get('[data-slot=card-footer]')
      .findAll('a')
      .map(link => [link.text(), link.attributes('href')])

  expect(footerLinks({ type: 'docker' })).toEqual([
    ['Logs', '/applications/demo/web/logs'],
    ['Metrics', '/applications/demo/web/metrics'],
  ])
  expect(footerLinks({ type: 'git' })).toEqual([
    ['Builds', '/applications/demo/web/builds'],
    ['Logs', '/applications/demo/web/logs'],
    ['Metrics', '/applications/demo/web/metrics'],
  ])
})

it("shows a custom health check with its timings, and nothing for the image's own or none", () => {
  const card = (healthCheck: HealthCheck | null) =>
    mount(ApplicationHeader, {
      props: { application: application(0, healthCheck), loadApplication: async () => {} },
      global: {
        stubs: {
          DeployApplicationButton: true,
          StopApplicationButton: true,
          EditApplicationButton: true,
          RouterLink: linkStub,
        },
      },
    }).text()

  expect(card(null)).not.toContain('Health Check')
  expect(card({ mode: 'none' })).not.toContain('Health Check')
  const text = card({
    mode: 'custom',
    command: 'curl -f localhost/health',
    interval: 10,
    timeout: 5,
    retries: 1,
    start_period: 0,
  }).replace(/\s+/g, ' ')
  expect(text).toContain('Health Check')
  expect(text).toContain(
    'curl -f localhost/health every 10 s · timeout 5 s · 1 retry · start period 0 s'
  )
})

it('shows the limits set, memory in GB when it is whole, and nothing when none is', () => {
  const card = (memory: number | null, cpus: number | null) =>
    mount(ApplicationHeader, {
      props: {
        application: { ...application(0), memory_limit_mb: memory, cpu_limit: cpus },
        loadApplication: async () => {},
      },
      global: {
        stubs: {
          DeployApplicationButton: true,
          StopApplicationButton: true,
          EditApplicationButton: true,
          RouterLink: linkStub,
        },
      },
    }).text()

  expect(card(null, null)).not.toContain('Limits')
  expect(card(512, null)).toContain('Limits512 MB memory')
  expect(card(2048, 0.5)).toContain('Limits2 GB memory · 0.5 CPUs')
  expect(card(null, 1)).toContain('Limits1 CPU')
})

it('shows Emergency Mode with its help tooltip only when it is enabled', async () => {
  const mountHeader = (emergencyMode: boolean) =>
    mount(ApplicationHeader, {
      props: {
        application: { ...application(0), emergency_mode: emergencyMode },
        loadApplication: async () => {},
      },
      global: {
        stubs: {
          DeployApplicationButton: true,
          StopApplicationButton: true,
          EditApplicationButton: true,
          RouterLink: linkStub,
        },
      },
      attachTo: document.body,
    })

  const off = mountHeader(false)
  expect(off.find('[data-emergency-mode]').exists()).toBe(false)
  off.unmount()

  const on = mountHeader(true)
  const section = on.get('[data-emergency-mode]')
  expect(section.text()).toContain('Emergency Mode')
  expect(section.text()).toContain('Enabled')

  await section.get('button[aria-label="Help"]').trigger('click')
  await flushPromises()
  expect(document.body.querySelector('[role="tooltip"]')?.textContent?.trim()).toContain(
    'Containers deploy idle, without starting the application'
  )
  on.unmount()
  document.body.innerHTML = ''
})

const sampleBuild = (overrides: Partial<Build> = {}): Build => ({
  task_id: 'b1',
  status: 'running',
  worker: 'w1',
  ref: 'main',
  sha: 'a'.repeat(40),
  commit_url: `https://github.com/user/web/commit/${'a'.repeat(40)}`,
  digest: null,
  reason: null,
  queued_at: '2026-12-13T10:00:00Z',
  started_at: '2026-12-13T10:00:05Z',
  finished_at: null,
  deploys: [],
  deployed_on: [],
  ...overrides,
})

function mountGit(latest_build: Build | null, loadApplication = async () => {}) {
  return mount(ApplicationHeader, {
    props: { application: { ...application(0), type: 'git', latest_build }, loadApplication },
    global: {
      stubs: {
        DeployApplicationButton: true,
        StopApplicationButton: true,
        EditApplicationButton: true,
        RouterLink: RouterLinkStub,
      },
    },
  })
}

const cancelButton = '[data-latest-build] button'
const confirmCancel = () =>
  [...document.querySelectorAll<HTMLButtonElement>('[role=dialog] button')].find(
    button => button.textContent?.trim() === 'Cancel build'
  )

it('closes the banner confirmation when a queued build is replaced', async () => {
  const wrapper = mountGit(sampleBuild({ status: 'queued' }))
  await wrapper.get(cancelButton).trigger('click')
  await flushPromises()
  expect(confirmCancel()).toBeDefined()
  await wrapper.setProps({
    application: {
      ...wrapper.props('application'),
      latest_build: sampleBuild({ task_id: 'b2', status: 'queued' }),
    },
  })
  await flushPromises()
  expect(confirmCancel()).toBeUndefined()
  expect(wrapper.get(cancelButton).text()).toBe('Cancel')
  expect(cancelBuild).not.toHaveBeenCalled()
})

it('keeps the new banner cancellable when the previous cancellation returns', async () => {
  let finish!: (result: { outcome: 'cancelling' }) => void
  vi.mocked(cancelBuild).mockReturnValueOnce(new Promise(resolve => (finish = resolve)))
  const wrapper = mountGit(sampleBuild())
  await wrapper.get(cancelButton).trigger('click')
  await flushPromises()
  confirmCancel()!.click()
  expect(cancelBuild).toHaveBeenCalledWith('demo', 'web', 'b1')
  await wrapper.setProps({
    application: { ...wrapper.props('application'), latest_build: sampleBuild({ task_id: 'b2' }) },
  })
  finish({ outcome: 'cancelling' })
  await flushPromises()
  expect(wrapper.get(cancelButton).text()).toBe('Cancel')
  expect(wrapper.get('[data-latest-build]').text()).toContain('Building')
})

it('shows the latest build banner with logs link and cancel when building, and hides it on success', async () => {
  const loadApplication = vi.fn(async () => {})
  expect(
    mountGit(sampleBuild({ status: 'succeeded' }))
      .find('[data-latest-build]')
      .exists()
  ).toBe(false)

  const running = mountGit(sampleBuild({ status: 'running' }), loadApplication)
  expect(running.get('[data-latest-build]').text()).toContain('Building')
  expect(running.get('[data-latest-build]').text()).toContain(`main · ${'a'.repeat(7)}`)
  expect(running.get('[data-builds-button]').find('[role=img]').attributes('aria-label')).toBe(
    'Building'
  )
  await running.get(cancelButton).trigger('click')
  await flushPromises()
  confirmCancel()!.click()
  await flushPromises()
  expect(cancelBuild).toHaveBeenCalledWith('demo', 'web', 'b1')
  expect(loadApplication).toHaveBeenCalledOnce()

  const failed = mountGit(
    sampleBuild({
      status: 'failed',
      reason: 'Dockerfile syntax error',
      finished_at: '2026-12-13T10:01:00Z',
    })
  )
  expect(failed.get('[data-latest-build]').text()).toContain('Failed')
  expect(failed.get('[data-latest-build-reason]').text()).toBe('Dockerfile syntax error')
  expect(failed.find(cancelButton).exists()).toBe(false)
  expect(failed.get('[data-builds-button]').find('[role=img]').attributes('aria-label')).toBe(
    'Failed'
  )
})

it('shows the name, which its label may not tell', () => {
  expect(mountHeader(0).get('[data-name]').text()).toContain('web')
})

it('requires fresh consent to delete S3 backups after cancelling', async () => {
  setS3State('ok')
  const wrapper = mountHeader(0)
  const open = async () => {
    await wrapper.get('button[aria-label="Delete"]').trigger('click')
    await flushPromises()
    return document.body.querySelector('[role=dialog]')!
  }
  const checkbox = (dialog: Element) => dialog.querySelector<HTMLButtonElement>('[role=checkbox]')!
  const action = (dialog: Element, label: string) =>
    [...dialog.querySelectorAll('button')].find(b => b.textContent?.trim() === label)!
  let dialog = await open()
  expect(dialog.textContent).toContain('Also delete the S3 backups')
  expect(checkbox(dialog).getAttribute('aria-checked')).toBe('false')
  checkbox(dialog).click()
  await flushPromises()
  expect(checkbox(dialog).getAttribute('aria-checked')).toBe('true')
  action(dialog, 'Cancel').click()
  await flushPromises()
  dialog = await open()
  expect(checkbox(dialog).getAttribute('aria-checked')).toBe('false')
  checkbox(dialog).click()
  await flushPromises()
  action(dialog, 'Delete').click()
  await flushPromises()
  expect(deleteApplication).toHaveBeenCalledWith('demo', 'web', true)
  wrapper.unmount()
})

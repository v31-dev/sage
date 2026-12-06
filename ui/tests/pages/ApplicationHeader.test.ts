import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import ApplicationHeader from '@/pages/Application/ApplicationHeader.vue'
import { type Application, type HealthCheck } from '@/services/api'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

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

function deleteButton(containerCount: number) {
  const wrapper = mount(ApplicationHeader, {
    props: { application: application(containerCount), loadApplication: async () => {} },
    global: {
      stubs: {
        DeployApplicationButton: true,
        StopApplicationButton: true,
        EditApplicationButton: true,
      },
    },
  })
  return wrapper.findAll('button').find(button => button.attributes('aria-label') === 'Delete')!
}

beforeEach(() => setActivePinia(createPinia()))

it('allows deleting only an application with no containers', () => {
  expect(deleteButton(1).attributes('disabled')).toBeDefined()
  expect(deleteButton(0).attributes('disabled')).toBeUndefined()
})

it("shows the header's Edit, Delete and more actions as icons", () => {
  const wrapper = mount(ApplicationHeader, {
    props: { application: application(0), loadApplication: async () => {} },
    global: { stubs: { DeployApplicationButton: true, StopApplicationButton: true } },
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

it("shows a custom health check with its timings, and nothing for the image's own or none", () => {
  const card = (healthCheck: HealthCheck | null) =>
    mount(ApplicationHeader, {
      props: { application: application(0, healthCheck), loadApplication: async () => {} },
      global: {
        stubs: {
          DeployApplicationButton: true,
          StopApplicationButton: true,
          EditApplicationButton: true,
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
  await on.vm.$nextTick()
  expect(document.body.querySelector('[role="tooltip"]')?.textContent?.trim()).toContain(
    'Containers deploy idle, without starting the application'
  )
  on.unmount()
  document.body.innerHTML = ''
})

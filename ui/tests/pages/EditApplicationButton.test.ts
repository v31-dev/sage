import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import EditApplicationButton from '@/pages/Application/EditApplicationButton.vue'
import { type Application, type HealthCheck, updateApplication } from '@/services/api'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  updateApplication: vi.fn(async () => ({})),
}))

const CUSTOM: HealthCheck = {
  mode: 'custom',
  command: 'curl -f localhost/health',
  interval: 10,
  timeout: 5,
  retries: 2,
  start_period: 30,
}

async function open(healthCheck: HealthCheck | null) {
  const inline = { template: '<div><slot /></div>' }
  const wrapper = mount(EditApplicationButton, {
    props: {
      application: {
        name: 'web',
        label: 'Web',
        type: 'docker',
        image: 'nginx',
        path: 'Dockerfile',
        project: { name: 'demo', label: 'Demo' },
        health_check: healthCheck,
      } as unknown as Application,
      loadApplication: async () => {},
    },
    global: {
      stubs: {
        Dialog: inline,
        DialogTrigger: inline,
        DialogContent: inline,
        DialogHeader: inline,
        DialogTitle: inline,
        DialogDescription: inline,
        DialogFooter: inline,
      },
    },
  })
  await wrapper.get('button[aria-label=Edit]').trigger('click')
  return wrapper
}

async function saved(wrapper: Awaited<ReturnType<typeof open>>) {
  await wrapper
    .findAll('button')
    .find(button => button.text() === 'Save')!
    .trigger('click')
  await flushPromises()
  return vi.mocked(updateApplication).mock.lastCall![2].health_check
}

beforeEach(() => vi.mocked(updateApplication).mockClear())

it("keeps the image's own check and shows no custom fields", async () => {
  const wrapper = await open(null)
  expect(wrapper.find('#health-command').exists()).toBe(false)
  expect(await saved(wrapper)).toBeNull()
})

it('keeps a check turned off', async () => {
  expect(await saved(await open({ mode: 'none' }))).toEqual({ mode: 'none' })
})

it('saves a custom check with its timings as numbers', async () => {
  const wrapper = await open(CUSTOM)
  expect(
    ['command', 'interval', 'timeout', 'retries', 'start_period'].map(
      key => (wrapper.get(`#health-${key}`).element as HTMLInputElement).value
    )
  ).toEqual(['curl -f localhost/health', '10', '5', '2', '30'])
  await wrapper.get('#health-interval').setValue('15')
  expect(await saved(wrapper)).toEqual({ ...CUSTOM, interval: 15 })
})

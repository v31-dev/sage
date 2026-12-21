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

async function open(
  healthCheck: HealthCheck | null,
  fields: {
    memory_limit_mb?: number | null
    cpu_limit?: number | null
    emergency_mode?: boolean
  } = {}
) {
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
        memory_limit_mb: null,
        cpu_limit: null,
        emergency_mode: false,
        ...fields,
      } as unknown as Application,
      loadApplication: async () => {},
    },
    global: {
      stubs: {
        Dialog: {
          template: `<div><slot /><button data-dismiss @click="$emit('update:open', false)" /></div>`,
        },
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
  return vi.mocked(updateApplication).mock.lastCall![2]
}

beforeEach(() => vi.mocked(updateApplication).mockClear())

it('keeps Edit busy after dismissal until the saved application has refreshed', async () => {
  const wrapper = await open(null)
  let finish!: () => void
  await wrapper.setProps({
    loadApplication: () => new Promise<void>(resolve => (finish = resolve)),
  })
  await saved(wrapper)
  await wrapper.get('[data-dismiss]').trigger('click')
  const edit = wrapper.get<HTMLButtonElement>('button[aria-label=Edit]')
  expect(edit.element.disabled).toBe(true)
  expect(edit.find('.animate-spin').exists()).toBe(true)

  finish()
  await flushPromises()
  expect(edit.element.disabled).toBe(false)
  expect(edit.find('.animate-spin').exists()).toBe(false)
})

it('allows editing again after a refused save', async () => {
  const wrapper = await open(null)
  vi.mocked(updateApplication).mockRejectedValueOnce(new Error('Refused'))
  await saved(wrapper)
  expect(wrapper.text()).toContain('Refused')
  expect(wrapper.get<HTMLButtonElement>('button[aria-label=Edit]').element.disabled).toBe(false)
})

it('requires a label, as the manager does', async () => {
  const wrapper = await open(null)
  await wrapper.get('#label').setValue('   ')
  await wrapper
    .findAll('button')
    .find(button => button.text() === 'Save')!
    .trigger('click')
  await flushPromises()

  expect(updateApplication).not.toHaveBeenCalled()
  expect(wrapper.text()).toContain('Application label is required')
})

it('names its label field Label, as the other forms do', async () => {
  const wrapper = await open(null)
  expect(wrapper.get('label[for="label"]').text()).toBe('Label')
})

it("keeps the image's own check and shows no custom fields", async () => {
  const wrapper = await open(null)
  expect(wrapper.find('#health-command').exists()).toBe(false)
  expect((await saved(wrapper)).health_check).toBeNull()
})

it('keeps a check turned off', async () => {
  expect((await saved(await open({ mode: 'none' }))).health_check).toEqual({ mode: 'none' })
})

it('saves a custom check with its timings as numbers', async () => {
  const wrapper = await open(CUSTOM)
  expect(
    ['command', 'interval', 'timeout', 'retries', 'start_period'].map(
      key => (wrapper.get(`#health-${key}`).element as HTMLInputElement).value
    )
  ).toEqual(['curl -f localhost/health', '10', '5', '2', '30'])
  await wrapper.get('#health-interval').setValue('15')
  expect((await saved(wrapper)).health_check).toEqual({ ...CUSTOM, interval: 15 })
})

it('saves no limits when the fields are blank', async () => {
  const fields = await saved(await open(null))
  expect([fields.memory_limit_mb, fields.cpu_limit]).toEqual([null, null])
})

it('shows a whole number of GB in GB and saves memory in MB', async () => {
  const wrapper = await open(null, { memory_limit_mb: 2048, cpu_limit: 0.5 })
  expect((wrapper.get('#memory-limit').element as HTMLInputElement).value).toBe('2')
  expect((wrapper.get('#cpu-limit').element as HTMLInputElement).value).toBe('0.5')
  await wrapper.get('#memory-limit').setValue('1.5')
  const fields = await saved(wrapper)
  expect([fields.memory_limit_mb, fields.cpu_limit]).toEqual([1536, 0.5])
})

it('keeps memory that is not a whole number of GB in MB', async () => {
  const wrapper = await open(null, { memory_limit_mb: 300 })
  await wrapper.get('#cpu-limit').setValue('')
  const fields = await saved(wrapper)
  expect((wrapper.get('#memory-limit').element as HTMLInputElement).value).toBe('300')
  expect([fields.memory_limit_mb, fields.cpu_limit]).toEqual([300, null])
})

it('turns Emergency mode on and keeps it on until it is turned off', async () => {
  const off = await open(null)
  expect(off.get('#emergency-mode').attributes('aria-checked')).toBe('false')
  await off.get('#emergency-mode').trigger('click')
  expect((await saved(off)).emergency_mode).toBe(true)

  const on = await open(null, { emergency_mode: true })
  expect(on.get('#emergency-mode').attributes('aria-checked')).toBe('true')
  expect((await saved(on)).emergency_mode).toBe(true)
  await on.get('#emergency-mode').trigger('click')
  expect((await saved(on)).emergency_mode).toBe(false)
})

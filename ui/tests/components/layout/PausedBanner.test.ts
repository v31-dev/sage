import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import PausedBanner from '@/components/layout/PausedBanner.vue'
import { resumeSage, type AppInfo } from '@/services/api'
import { useAppStore } from '@/stores/app'

vi.mock('vue-sonner', () => ({ toast: { error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  resumeSage: vi.fn(),
}))

function shown(state: AppInfo['state']) {
  useAppStore().info = { state } as AppInfo
  return mount(PausedBanner, { global: { stubs: { RouterLink: RouterLinkStub } } })
}

const resumeButton = (wrapper: ReturnType<typeof shown>) =>
  wrapper.findAll('button').find(button => button.text().includes('Resume'))!

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(resumeSage).mockReset()
  vi.mocked(toast.error).mockReset()
})

describe('the paused banner', () => {
  it('shows only while Sage is paused or stopping', () => {
    expect(shown('running').text()).toBe('')
    expect(shown('paused').text()).toContain('Sage is paused')
    expect(shown('stopping').text()).toContain('Sage is stopping')
    expect(resumeButton(shown('stopping'))).toBeUndefined()
  })

  it('resumes Sage and goes away', async () => {
    vi.mocked(resumeSage).mockResolvedValue({ state: 'running' })
    const wrapper = shown('paused')

    await resumeButton(wrapper).trigger('click')
    await flushPromises()

    expect(resumeSage).toHaveBeenCalledOnce()
    expect(wrapper.text()).toBe('')
  })

  it('says why Sage could not be resumed, and stays', async () => {
    vi.mocked(resumeSage).mockRejectedValue(new Error('A restore is in progress'))
    const wrapper = shown('paused')

    await resumeButton(wrapper).trigger('click')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('A restore is in progress')
    expect(wrapper.text()).toContain('Sage is paused')
    expect(resumeButton(wrapper).attributes('disabled')).toBeUndefined()
  })
})

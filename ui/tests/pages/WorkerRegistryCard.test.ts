import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WorkerRegistryCard from '@/pages/Worker/WorkerRegistryCard.vue'
import {
  cleanWorkerRegistry,
  type Worker,
  type WorkerRegistry,
  type WorkerRegistryBuild,
} from '@/services/api'
import { worker as listed } from '../helpers/workers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  cleanWorkerRegistry: vi.fn(async () => ({ task_id: 'clean-1' })),
}))

const SHA = 'a'.repeat(40)
const DIGEST = `sha256:${'b'.repeat(64)}`

const registryBuild = (overrides: Partial<WorkerRegistryBuild> = {}): WorkerRegistryBuild => ({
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
  finished_at: '2026-12-13T10:01:00Z',
  deploys: [],
  deployed_on: ['w1'],
  application: { id: 1, name: 'web', label: 'Web', project: { name: 'demo', label: 'Demo' } },
  ...overrides,
})

const confirmation = {
  props: ['triggerText', 'onConfirm', 'disabled', 'disabledReason'],
  template:
    '<button data-cleanup :disabled="disabled" :data-reason="disabled ? disabledReason : undefined" @click="onConfirm()">{{ triggerText }}</button>',
}

function mountCard(registry: WorkerRegistry, workerOverrides: Partial<Worker> = {}) {
  const loadWorkerStatus = vi.fn(async () => {})
  const current: Worker = {
    ...listed('w1', 'online', {
      subdomain: 'red',
      builds: true,
      report: {
        knowledge: 'known',
        traefik_reachable: true,
        stack_down: [],
        stack: [
          ['traefik', 'running'],
          ['registry', 'running'],
        ],
        containers: 1,
      },
    }),
    containers: [],
    removal_refusal: null,
    registry,
    ...workerOverrides,
  }
  const wrapper = mount(WorkerRegistryCard, {
    props: { worker: current, registry, loadWorkerStatus },
    global: {
      stubs: {
        RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
        CopyButton: true,
        ConfirmationButton: confirmation,
      },
    },
  })
  return { wrapper, loadWorkerStatus }
}

beforeEach(() => {
  vi.mocked(cleanWorkerRegistry).mockClear()
})

describe('WorkerRegistryCard', () => {
  it('shows registry host, active builds, stored images with build links, and deployed badges', () => {
    const { wrapper } = mountCard({
      host: 'registry.red.int.example.test',
      cleaning: false,
      active_builds: [
        registryBuild({ task_id: 'b2', status: 'running', digest: null, deployed_on: [] }),
      ],
      images: [registryBuild()],
    })

    expect(wrapper.get('[data-registry-host]').text()).toBe('registry.red.int.example.test')
    expect(wrapper.get('[data-registry-count]').text()).toBe('1 image')
    expect(wrapper.get('[data-active-build]').text()).toContain('Demo / Web')
    expect(wrapper.get('[data-active-build]').text()).toContain('Building')
    const image = wrapper.get('[data-registry-image]')
    expect(image.text()).toContain('Demo / Web')
    expect(image.text()).toContain('Deployed on w1')
    expect(image.text()).toContain('b'.repeat(12))
    expect(image.find('a[href="/applications/demo/web/builds?build=b1"]').exists()).toBe(true)
  })

  it('shows an empty message when no images are stored', () => {
    const { wrapper } = mountCard({
      host: 'registry.red.int.example.test',
      cleaning: false,
      active_builds: [],
      images: [],
    })

    expect(wrapper.get('[data-registry-empty]').text()).toContain('No images stored')
  })

  it('triggers cleanup on confirmation and disables it while cleaning or offline', async () => {
    const { wrapper, loadWorkerStatus } = mountCard({
      host: 'registry.red.int.example.test',
      cleaning: false,
      active_builds: [],
      images: [],
    })

    await wrapper.get('[data-cleanup]').trigger('click')
    await flushPromises()
    expect(cleanWorkerRegistry).toHaveBeenCalledWith('w1')
    expect(loadWorkerStatus).toHaveBeenCalledOnce()

    const cleaning = mountCard({
      host: 'registry.red.int.example.test',
      cleaning: true,
      active_builds: [],
      images: [],
    }).wrapper
    expect(cleaning.get('[data-cleanup]').attributes('disabled')).toBeDefined()
    expect(cleaning.get('[data-cleanup]').text()).toBe('Cleaning...')
    expect(cleaning.get('[data-cleanup]').attributes('data-reason')).toBe(
      'The registry is being cleaned up.'
    )

    const offline = mountCard(
      { host: 'registry.red.int.example.test', cleaning: false, active_builds: [], images: [] },
      { view: { status: 'offline', reason: 'ssh_unreachable', detail: null, ready: false } }
    ).wrapper
    expect(offline.get('[data-cleanup]').attributes('disabled')).toBeDefined()
    expect(offline.get('[data-cleanup]').attributes('data-reason')).toBe(
      'This worker is not online.'
    )
  })
})

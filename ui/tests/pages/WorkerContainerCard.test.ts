import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import WorkerContainerCard from '@/pages/Worker/WorkerContainerCard.vue'
import type { Container, Worker, WorkerStatus } from '@/services/api'
import { container } from '../helpers/containers'
import { worker } from '../helpers/workers'

function mountCard(
  status: WorkerStatus,
  overrides: Partial<Container> = {},
  reason: string | null = null
) {
  return mount(WorkerContainerCard, {
    props: {
      worker: {
        ...worker('w1', status),
        view: { status, reason, detail: null, ready: false },
      } as unknown as Worker,
      container: container(overrides),
      loadWorkerStatus: async () => {},
    },
    global: { stubs: { ContainerStatus: true, RouterLink: { template: '<a><slot /></a>' } } },
  })
}

const actions = (wrapper: ReturnType<typeof mountCard>) =>
  wrapper
    .find('[data-slot=card-action]')
    .findAll('button')
    .map(button => [button.text(), button.attributes('aria-label')])

describe("the worker page's container card", () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })
  it('is named as the kept data beside it is, with its ID', () => {
    const application = { name: 'web', label: 'Shop', project: { name: 'demo', label: 'Demo' } }
    const wrapper = mountCard('online', { application })
    expect(wrapper.get('[data-slot=card-title]').text()).toBe('demo-web')
    expect(wrapper.get('[data-id]').text()).toBe('c1')
  })

  it.each(['offline', 'broken'] as const)(
    'offers Force Delete as an icon while the worker is %s',
    status => {
      expect(actions(mountCard(status))).toEqual([['', 'Force Delete']])
    }
  )

  it.each(['owned_elsewhere', 'other_worker'])(
    'offers Force Delete while its machine is not its own: %s',
    reason => {
      const wrapper = mountCard('not ready', {}, reason)
      expect(actions(wrapper)).toEqual([['', 'Force Delete']])
    }
  )

  it('offers no Force Delete while the worker is not ready for another reason', () => {
    const wrapper = mountCard('not ready', {}, 'setup_failed')
    expect(wrapper.find('[data-slot=card-action]').exists()).toBe(false)
  })

  it('offers no Force Delete while the worker is online', () => {
    expect(mountCard('online').find('[data-slot=card-action]').exists()).toBe(false)
  })

  it.each([
    ['running', { live: 'force_delete' as const }],
    ['queued', { queued: [{ operation: 'force_delete' as const, task_id: 't1', after: null }] }],
  ])('disables Force Delete while a forced Delete is %s', (_label, overrides) => {
    const wrapper = mountCard('offline', overrides)
    const confirmation = wrapper.findComponent(ConfirmationButton)
    expect(wrapper.find('[data-slot=card-action] button').attributes('disabled')).toBeDefined()
    expect(confirmation.props('disabled')).toBe(true)
    expect(confirmation.props('disabledReason')).toBe('This container is being deleted.')
  })

  it.each([
    ['running', { live: 'delete' as const }],
    ['queued', { queued: [{ operation: 'delete' as const, task_id: 't1', after: null }] }],
  ])('keeps Force Delete enabled while a non-forced Delete is %s', (_label, overrides) => {
    const button = mountCard('offline', overrides).find('[data-slot=card-action] button')
    expect(button.attributes('disabled')).toBeUndefined()
  })
})

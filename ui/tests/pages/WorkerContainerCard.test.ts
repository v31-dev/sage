import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import ConfirmationButton from '@/components/ConfirmationButton.vue'
import WorkerContainerCard from '@/pages/Worker/WorkerContainerCard.vue'
import type { Container, Worker, WorkerStatus } from '@/services/api'
import { container } from '../helpers/containers'
import { worker } from '../helpers/workers'

function mountCard(status: WorkerStatus, overrides: Partial<Container> = {}) {
  return mount(WorkerContainerCard, {
    props: {
      worker: worker('w1', status) as unknown as Worker,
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
  it('offers Force Delete as an icon while the worker is offline', () => {
    expect(actions(mountCard('offline'))).toEqual([['', 'Force Delete']])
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

import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'vue-sonner'
import type { Component } from 'vue'
import ActionButton from '@/components/ActionButton.vue'
import DeleteContainerButton from '@/pages/Application/DeleteContainerButton.vue'
import DeployApplicationButton from '@/pages/Application/DeployApplicationButton.vue'
import StopApplicationButton from '@/pages/Application/StopApplicationButton.vue'
import VolumeBackupButton from '@/pages/Application/VolumeBackupButton.vue'
import VolumeCard from '@/pages/Application/VolumeCard.vue'
import {
  createVolumeBackup,
  deleteContainer,
  deleteVolume,
  deployApplication,
  deployContainer,
  stopApplication,
  stopContainer,
  type Application,
  type Container,
  type Volume,
} from '@/services/api'
import { useAppStore } from '@/stores/app'
import { setS3State } from '../helpers/app'
import { container, deployedTarget } from '../helpers/containers'
import { worker } from '../helpers/workers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  deployApplication: vi.fn(async () => ({ task_ids: [] })),
  deployContainer: vi.fn(async () => ({ task_id: 't1' })),
  stopApplication: vi.fn(async () => ({ task_ids: [] })),
  stopContainer: vi.fn(async () => ({ task_id: 't1' })),
  deleteContainer: vi.fn(async () => ({ task_id: 't1' })),
  createVolumeBackup: vi.fn(async () => ({ task_ids: [] })),
  deleteVolume: vi.fn(async () => {}),
}))

// The confirmation dialog, confirmed at a click on its trigger.
// Confirmed as soon as it is clicked; its disabled reason is what its tooltip would say.
const confirmation = {
  props: ['triggerText', 'body', 'disabled', 'disabledReason', 'onConfirm'],
  template:
    '<button :disabled="disabled" :data-body="body" :data-reason="disabled ? disabledReason : undefined" @click="onConfirm()">{{ triggerText }}</button>',
}

const stopped = (id: string, overrides: Partial<Container> = {}) =>
  container({
    id,
    view: { headline: 'inactive', config: 'current', reason: null, detail: null },
    target: deployedTarget('stopped'),
    ...overrides,
  })

const application = (containers: Container[]) =>
  ({
    name: 'web',
    project: { name: 'demo', label: 'Demo' },
    type: 'docker',
    image: 'nginx:latest',
    containers,
  }) as unknown as Application
const gitApplication = (containers: Container[]) =>
  ({
    ...application(containers),
    type: 'git',
    image: null,
    repo: 'https://git.example.test/web.git',
    path: 'Dockerfile',
  }) as Application

function mountButton(component: unknown, props: Record<string, unknown>) {
  const loadApplication = vi.fn(async () => {})
  const wrapper = mount(component as Component, {
    props: { loadApplication, ...props },
    global: { stubs: { ConfirmationButton: confirmation } },
  })
  return { wrapper, loadApplication }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('Deploy', () => {
  it('of one container asks for its Deploy, then loads the page again', async () => {
    const one = stopped('c2')
    const { wrapper, loadApplication } = mountButton(DeployApplicationButton, {
      application: application([stopped('c1'), one]),
      container: one,
    })

    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(deployContainer).toHaveBeenCalledWith('demo', 'web', 'c2')
    expect(deployApplication).not.toHaveBeenCalled()
    expect(loadApplication).toHaveBeenCalledOnce()
  })

  it('of all asks for Deploy all', async () => {
    const { wrapper } = mountButton(DeployApplicationButton, {
      application: application([stopped('c1')]),
    })

    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(deployApplication).toHaveBeenCalledWith('demo', 'web')
  })

  it.each([
    ['no containers', [], true],
    ['every container refusing', [stopped('c1', { live: 'deploy' })], true],
    [
      'one container refusing and one taking it',
      [stopped('c1', { live: 'deploy' }), stopped('c2')],
      true,
    ],
    ['every container taking it', [stopped('c1'), stopped('c2')], false],
    ['one incomplete restore', [stopped('c1', { restore_incident: 'r1' }), stopped('c2')], true],
    ['an automatic backup running', [stopped('c1', { live: 'backup_automatic' })], false],
    [
      'one container recovering and one taking it',
      [
        stopped('c1', {
          view: { headline: 'recovering', config: 'current', reason: 'interrupted', detail: null },
        }),
        stopped('c2'),
      ],
      true,
    ],
  ])('of all with %s is disabled: %s', (_name, containers, disabled) => {
    const { wrapper } = mountButton(DeployApplicationButton, {
      application: application(containers),
    })

    expect(wrapper.get('button').attributes('disabled') !== undefined).toBe(disabled)
  })

  it('asks first while a build of the application is queued or running, then deploys', async () => {
    const one = stopped('c1')
    const { wrapper } = mountButton(DeployApplicationButton, {
      application: {
        ...application([one]),
        latest_build: {
          task_id: 'b1',
          status: 'running',
          worker: 'w1',
          ref: 'main',
          sha: null,
          commit_url: null,
          digest: null,
          reason: null,
          queued_at: null,
          started_at: '2026-12-13T10:00:00Z',
          finished_at: null,
          deploys: [],
          deployed_on: [],
        },
      },
      container: one,
    })
    const trigger = wrapper.get('button')

    expect(trigger.attributes('data-body')).toContain(
      'Deploying again cancels the current build; any other container waiting for it keeps what it runs.'
    )
    await trigger.trigger('click')
    await flushPromises()

    expect(deployContainer).toHaveBeenCalledWith('demo', 'web', 'c1')
  })

  it.each([
    ['no worker', [], true],
    ['a worker without builds', [worker('w1')], true],
    [
      'a worker with builds that is not set up',
      [worker('w1', 'offline', { builds: true, setup: null })],
      true,
    ],
    [
      'a worker with builds that is unreachable',
      [worker('w1', 'offline', { builds: true, ssh: 'unreachable' })],
      true,
    ],
    ['a worker with builds being removed', [worker('w1', 'removing', { builds: true })], true],
    [
      'a worker with builds reachable and set up',
      [worker('w1', 'not ready', { builds: true })],
      false,
    ],
  ])('of a Git application with %s is disabled: %s', (_name, workers, disabled) => {
    useAppStore().workers = workers
    const { wrapper } = mountButton(DeployApplicationButton, {
      application: gitApplication([stopped('c1')]),
    })

    expect(wrapper.get('button').attributes('disabled') !== undefined).toBe(disabled)
  })

  it.each([
    ['a Docker application without an image', { image: null }, true],
    ['a Docker application with a blank image', { image: '   ' }, true],
    ['a Docker application with an image', {}, false],
    ['a Git application without a repository', { type: 'git', repo: null }, true],
    ['a Git application with a blank repository', { type: 'git', repo: ' ' }, true],
    ['a Git application without a Dockerfile path', { type: 'git', path: null }, true],
    ['a Git application with a blank Dockerfile path', { type: 'git', path: '  ' }, true],
    ['a Git application with a repository and a Dockerfile path', { type: 'git' }, false],
  ] as const)('of %s is disabled: %s', (_name, overrides, disabled) => {
    useAppStore().workers = [worker('w1', 'online', { builds: true })]
    const one = stopped('c1')
    const base = 'type' in overrides ? gitApplication([one]) : application([one])
    const props = { ...base, ...overrides } as Application
    const single = mountButton(DeployApplicationButton, { application: props, container: one })
    const all = mountButton(DeployApplicationButton, { application: props })

    expect([
      single.wrapper.get('button').attributes('disabled') !== undefined,
      all.wrapper.get('button').attributes('disabled') !== undefined,
    ]).toEqual([disabled, disabled])
  })

  it.each([
    [
      'a Stop waits',
      stopped('c1', { queued: [{ operation: 'stop', task_id: 't1', after: null }] }),
    ],
    [
      'a failed Stop waits to be asked again',
      stopped('c1', {
        view: { headline: 'stopping', config: 'current', reason: null, detail: null },
      }),
    ],
  ])('is disabled while %s', (_name, stopping) => {
    const { wrapper } = mountButton(DeployApplicationButton, {
      application: application([stopping]),
      container: stopping,
    })

    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
  })

  it('that is refused says why and loads nothing', async () => {
    vi.mocked(deployContainer).mockRejectedValueOnce(new Error('This container is being deleted.'))
    const one = stopped('c1')
    const { wrapper, loadApplication } = mountButton(DeployApplicationButton, {
      application: application([one]),
      container: one,
    })

    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('This container is being deleted.')
    expect(loadApplication).not.toHaveBeenCalled()
    expect(wrapper.get('button').attributes('disabled')).toBeUndefined()
  })
})

describe('why Deploy is disabled', () => {
  const reason = (wrapper: ReturnType<typeof mountButton>['wrapper']) =>
    wrapper.getComponent(ActionButton).props('reason')

  it.each([
    ['no containers', application([]), undefined, 'No containers to deploy.'],
    [
      'no image',
      { ...application([stopped('c1')]), image: null } as Application,
      undefined,
      'The application has no image.',
    ],
    [
      'a container being deleted, for Deploy all',
      application([stopped('c1'), stopped('c2', { live: 'delete' })]),
      undefined,
      'A container is being deleted.',
    ],
    [
      'its container busy, for its own Deploy',
      application([stopped('c1', { live: 'backup' })]),
      0,
      'This container is busy with another action.',
    ],
    ['nothing in the way', application([stopped('c1')]), undefined, ''],
  ] as const)('says so with %s', (_name, app, own, said) => {
    const { wrapper } = mountButton(DeployApplicationButton, {
      application: app,
      ...(own === undefined ? {} : { container: app.containers[own] }),
    })

    expect(reason(wrapper)).toBe(said)
    expect(wrapper.get('button').attributes('disabled') !== undefined).toBe(said !== '')
  })

  it('says so for a Git application with no worker that builds online', () => {
    useAppStore().workers = [worker('w1')]
    const { wrapper } = mountButton(DeployApplicationButton, {
      application: gitApplication([stopped('c1')]),
    })

    expect(reason(wrapper)).toBe('No worker that builds is online.')
  })
})

describe('why Stop is disabled', () => {
  it.each([
    ['no containers', [], false, 'No containers to stop.'],
    [
      'a container being deleted',
      [container({ live: 'delete' })],
      false,
      'A container is being deleted.',
    ],
    ['its container stopped with nothing on it', [stopped('c1')], true, 'It is already stopped.'],
    [
      'its Stop already asked',
      [container({ queued: [{ operation: 'stop', task_id: 't1', after: null }] })],
      true,
      'Its Stop is already asked.',
    ],
  ])('says so with %s', (_name, containers, own, said) => {
    const { wrapper } = mountButton(StopApplicationButton, {
      application: application(containers),
      ...(own ? { container: containers[0] } : {}),
    })

    expect(wrapper.get('button').attributes('data-reason')).toBe(said)
  })
})

describe('Stop', () => {
  it('of one container asks for its Stop, of all for Stop all, then loads the page again', async () => {
    const one = container({ id: 'c3' })
    const single = mountButton(StopApplicationButton, {
      application: application([one]),
      container: one,
    })
    const all = mountButton(StopApplicationButton, { application: application([one]) })

    await single.wrapper.get('button').trigger('click')
    await all.wrapper.get('button').trigger('click')
    await flushPromises()

    expect(stopContainer).toHaveBeenCalledWith('demo', 'web', 'c3')
    expect(stopApplication).toHaveBeenCalledOnce()
    expect([
      single.loadApplication.mock.calls.length,
      all.loadApplication.mock.calls.length,
    ]).toEqual([1, 1])
  })

  it.each([
    ['a Delete runs', container({ live: 'delete' })],
    [
      'a Delete waits',
      container({ queued: [{ operation: 'delete', task_id: 't1', after: null }] }),
    ],
    [
      'a failed Delete waits to be asked again',
      container({ view: { headline: 'deleting', config: 'current', reason: null, detail: null } }),
    ],
  ])('is disabled while %s', (_name, deleting) => {
    const { wrapper } = mountButton(StopApplicationButton, {
      application: application([deleting]),
      container: deleting,
    })

    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
  })

  it.each([
    ['a Deploy runs', container({ live: 'deploy' })],
    [
      'Sage recovers it',
      container({
        view: { headline: 'recovering', config: 'current', reason: 'interrupted', detail: null },
      }),
    ],
  ])('is enabled while %s, since a Stop takes it over', (_name, busy) => {
    const { wrapper } = mountButton(StopApplicationButton, {
      application: application([busy]),
      container: busy,
    })

    expect(wrapper.get('button').attributes('disabled')).toBeUndefined()
  })

  it.each([
    ['active with nothing on it', container(), 'Stop', false],
    [
      'failed with nothing on it',
      container({ view: { headline: 'error', config: 'current', reason: 'failed', detail: null } }),
      'Stop',
      false,
    ],
    [
      'a Deploy runs',
      container({
        live: 'deploy',
        view: { headline: 'deploying', config: 'current', reason: null, detail: null },
      }),
      'Cancel',
      false,
    ],
    [
      'a Deploy waits',
      container({ queued: [{ operation: 'deploy', task_id: 't1', after: null }] }),
      'Cancel',
      false,
    ],
    ['an automatic backup runs', container({ live: 'backup_automatic' }), 'Cancel', false],
    [
      'a start after reboot runs',
      container({
        live: 'reboot_start',
        view: { headline: 'starting', config: 'current', reason: null, detail: null },
      }),
      'Cancel',
      false,
    ],
    ['stopped with nothing on it', stopped('c1'), 'Stop', true],
    [
      'stopped with a backup waiting',
      stopped('c1', { queued: [{ operation: 'backup', task_id: 't1', after: null }] }),
      'Cancel',
      false,
    ],
    ['its Stop runs', container({ live: 'stop' }), 'Cancel', true],
    [
      'its Stop waits behind the Deploy it cancels',
      container({ live: 'deploy', queued: [{ operation: 'stop', task_id: 't1', after: null }] }),
      'Cancel',
      true,
    ],
    [
      'a failed Stop waits to be asked again',
      container({ view: { headline: 'stopping', config: 'current', reason: null, detail: null } }),
      'Stop',
      false,
    ],
  ])('reads and is disabled, when %s: %s, %s', (_name, one, label, disabled) => {
    const { wrapper } = mountButton(StopApplicationButton, {
      application: application([one]),
      container: one,
    })
    const button = wrapper.get('button')

    expect([button.text(), button.attributes('disabled') !== undefined]).toEqual([label, disabled])
  })

  it('of all reads Stop all and is enabled with every container stopped', () => {
    const { wrapper } = mountButton(StopApplicationButton, {
      application: application([stopped('c1'), stopped('c2')]),
    })
    const button = wrapper.get('button')

    expect([button.text(), button.attributes('disabled')]).toEqual(['Stop all', undefined])
  })

  it('of all is disabled while any container is being deleted, and not while one recovers', () => {
    const recovering = container({
      id: 'c1',
      view: { headline: 'recovering', config: 'current', reason: 'interrupted', detail: null },
    })
    const deleting = container({ id: 'c2', live: 'delete' })
    const of = (containers: Container[]) =>
      mountButton(StopApplicationButton, { application: application(containers) })
        .wrapper.get('button')
        .attributes('disabled')

    expect([of([recovering, container({ id: 'c3' })]), of([recovering, deleting])]).toEqual([
      undefined,
      '',
    ])
  })
})

describe('Delete', () => {
  it('asks for the Delete of the container by its id, then loads the page again', async () => {
    const one = container({ id: 'c4' })
    const { wrapper, loadApplication } = mountButton(DeleteContainerButton, {
      application: application([one]),
      container: one,
    })

    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(deleteContainer).toHaveBeenCalledWith('demo', 'web', 'c4')
    expect(loadApplication).toHaveBeenCalledOnce()
  })

  it.each([
    [
      [],
      'Are you sure you want to delete this container? The data of all its volumes on this worker is deleted with it, also of volumes no longer in the application. This action cannot be undone.',
    ],
    [
      [
        { host: 'shop.example.test', name: 'shop' },
        { host: null, name: 'db' },
      ],
      'Are you sure you want to delete this container? The data of all its volumes on this worker is deleted with it, also of volumes no longer in the application. This action cannot be undone. Its domains are deleted ' +
        'with it: shop.example.test, db.',
    ],
  ])('names the domains deleted with the container: %j', (domains, body) => {
    const one = container({ domains: domains as Container['domains'] })
    const { wrapper } = mountButton(DeleteContainerButton, {
      application: application([one]),
      container: one,
    })

    expect(wrapper.get('button').attributes('data-body')).toBe(body)
  })

  it.each([
    ['running', { live: 'delete' as const }],
    ['waiting', { queued: [{ operation: 'delete' as const, task_id: 't1', after: null }] }],
    ['running, forced', { live: 'force_delete' as const }],
    [
      'waiting, forced',
      { queued: [{ operation: 'force_delete' as const, task_id: 't1', after: null }] },
    ],
  ])('is disabled while a Delete is %s, and says so', (_name, overrides) => {
    const one = container(overrides)
    const { wrapper } = mountButton(DeleteContainerButton, {
      application: application([one]),
      container: one,
    })

    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
    expect(wrapper.get('button').attributes('data-reason')).toBe('This container is being deleted.')
  })

  it('is enabled for a failed Delete waiting to be asked again, to ask it now', () => {
    const one = container({
      view: { headline: 'deleting', config: 'current', reason: null, detail: null },
    })
    const { wrapper } = mountButton(DeleteContainerButton, {
      application: application([one]),
      container: one,
    })

    expect(wrapper.get('button').attributes('disabled')).toBeUndefined()
  })
})

describe('a volume backup', () => {
  beforeEach(() => setS3State('ok'))

  const volume = { id: 'v1', name: 'data' } as Volume
  const inline = { template: '<div><slot /></div>' }
  const dialogStubs = {
    Dialog: inline,
    DialogTrigger: inline,
    DialogContent: inline,
    DialogHeader: inline,
    DialogTitle: inline,
    DialogDescription: inline,
    DialogFooter: inline,
  }

  it('asks for a backup of the volume, then loads the page again', async () => {
    const loadApplication = vi.fn(async () => {})
    const wrapper = mount(VolumeBackupButton, {
      props: {
        application: application([stopped('c1'), stopped('c2')]),
        volume,
        loadApplication,
      },
      global: { stubs: dialogStubs },
    })

    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(createVolumeBackup).toHaveBeenCalledWith('demo', 'web', 'data', undefined)
    expect(loadApplication).toHaveBeenCalledOnce()
  })

  it.each([
    ['no containers', []],
    ['a container running', [stopped('c1'), container({ id: 'c2' })]],
    ['a stopped container with its own operation running', [stopped('c1', { live: 'restore' })]],
  ])('is disabled with %s', (_name, containers) => {
    const { wrapper } = mountButton(VolumeBackupButton, {
      application: application(containers),
      volume,
    })

    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
  })
})

describe('a volume delete', () => {
  const volume = { name: 'data', path: '/data', backup_schedule: null } as Volume

  function mountCard(containers: Container[]) {
    const loadApplication = vi.fn(async () => {})
    const wrapper = mount(VolumeCard, {
      props: { application: application(containers), volume, loadApplication },
      global: {
        stubs: {
          ConfirmationButton: confirmation,
          VolumeBackupButton: true,
          VolumeRestoreDialog: true,
        },
      },
    })
    const button = wrapper.findAll('button').find(each => each.text() === 'Delete')!
    return { wrapper, button, loadApplication }
  }

  it("shows the card's Edit and Delete as icons", () => {
    const wrapper = mount(VolumeCard, {
      props: { application: application([]), volume, loadApplication: vi.fn(async () => {}) },
      global: { stubs: { VolumeBackupButton: true, VolumeRestoreDialog: true } },
    })

    expect(
      wrapper
        .get('[data-slot=card-action]')
        .findAll('button')
        .map(button => [button.text(), button.attributes('aria-label')])
    ).toEqual([
      ['', 'Edit'],
      ['', 'Delete'],
    ])
  })

  it.each([
    ['no containers', []],
    ['every container stopped', [stopped('c1'), stopped('c2')]],
  ])('with %s asks for the delete, then loads the page again', async (_name, containers) => {
    const { button, loadApplication } = mountCard(containers)

    expect(button.attributes('data-reason')).toBeUndefined()
    await button.trigger('click')
    await flushPromises()

    expect(deleteVolume).toHaveBeenCalledWith('demo', 'web', 'data', false)
    expect(loadApplication).toHaveBeenCalledOnce()
  })

  it.each([
    [
      'a container running',
      [stopped('c1'), container({ id: 'c2' })],
      'Deleting a volume needs every container stopped.',
    ],
    [
      'a container in error',
      [
        stopped('c1'),
        stopped('c2', {
          view: { headline: 'error', config: 'current', reason: 'unreachable', detail: null },
        }),
      ],
      'Deleting a volume needs every container stopped.',
    ],
    [
      'a stopped container with a Deploy waiting',
      [stopped('c1', { queued: [{ operation: 'deploy', task_id: 't1', after: null }] })],
      'A container has a pending action.',
    ],
  ])('is disabled with %s, and says why in its tooltip', (_name, containers, reason) => {
    const { button } = mountCard(containers)

    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('data-reason')).toBe(reason)
  })
})

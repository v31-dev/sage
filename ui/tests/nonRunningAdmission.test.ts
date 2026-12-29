import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '@/services/api'
import { useAppStore } from '@/stores/app'
import { itWhileBlocked } from './helpers/admission'
import AddContainerButton from '@/pages/Application/AddContainerButton.vue'
import AddVolumeButton from '@/pages/Application/AddVolumeButton.vue'
import DeployApplicationButton from '@/pages/Application/DeployApplicationButton.vue'
import EditApplicationButton from '@/pages/Application/EditApplicationButton.vue'
import FileDialog from '@/pages/Application/FileDialog.vue'
import ResponseHeadersCard from '@/pages/Application/ResponseHeadersCard.vue'
import VolumeBackupButton from '@/pages/Application/VolumeBackupButton.vue'
import VolumeBackupRow from '@/pages/Application/VolumeBackupRow.vue'
import VolumeCard from '@/pages/Application/VolumeCard.vue'
import AddApplicationButton from '@/pages/Applications/AddApplicationButton.vue'
import AddProjectButton from '@/pages/Applications/AddProjectButton.vue'
import EditProjectButton from '@/pages/Applications/EditProjectButton.vue'
import GlobalEnvDialog from '@/pages/Applications/GlobalEnvDialog.vue'
import ImportDialog from '@/pages/Applications/ImportDialog.vue'
import BackupsItem from '@/pages/Backup/BackupsItem.vue'
import BackupsMenu from '@/pages/Backup/BackupsMenu.vue'
import CreateBackupButton from '@/pages/Backup/CreateBackupButton.vue'
import S3ActionsMenu from '@/pages/Settings/S3ActionsMenu.vue'
import SettingsSection from '@/pages/Settings/SettingsSection.vue'
import ReleaseCard from '@/pages/Upgrade/ReleaseCard.vue'
import EditWorkerButton from '@/pages/Worker/EditWorkerButton.vue'
import AddWorkerButton from '@/pages/Workers/AddWorkerButton.vue'
import PausedBanner from '@/components/layout/PausedBanner.vue'
import { container, deployedTarget } from './helpers/containers'
import { menuStubs } from './helpers/menus'
import { worker } from './helpers/workers'

vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('vue-router', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  onBeforeRouteLeave: vi.fn(),
}))
vi.mock('@/lib/updates', () => ({
  watchState: vi.fn(() => ({ stop: vi.fn(), first: Promise.resolve(), refresh: vi.fn() })),
  watchFeed: vi.fn(() => ({ stop: vi.fn() })),
}))
vi.mock('@/services/api', async importOriginal => {
  const actual = await importOriginal<typeof import('@/services/api')>()
  return {
    ...actual,
    createApplication: vi.fn(async () => ({})),
    updateApplication: vi.fn(async () => ({})),
    createContainer: vi.fn(async () => ({})),
    deployApplication: vi.fn(async () => ({})),
    deployContainer: vi.fn(async () => ({})),
    createVolume: vi.fn(async () => ({})),
    updateVolume: vi.fn(async () => ({})),
    createApplicationFile: vi.fn(async () => ({})),
    updateApplicationFile: vi.fn(async () => ({})),
    createBackup: vi.fn(async () => ({})),
    discoverBackups: vi.fn(async () => ({})),
    discoverWorkerBackups: vi.fn(async () => ({})),
    createVolumeBackup: vi.fn(async () => ({})),
    createProject: vi.fn(async () => ({})),
    updateProject: vi.fn(async () => ({})),
    fetchGlobalEnv: vi.fn(async () => ({ env: 'A=1' })),
    updateGlobalEnv: vi.fn(async () => ({ env: 'A=1' })),
    fetchSetting: vi.fn(async () => ({ value: { endpoint: 'https://s3.example.test' } })),
    updateSetting: vi.fn(async () => ({ value: { endpoint: 'https://s3.example.test' } })),
    testSetting: vi.fn(async () => ({})),
    fetchRelease: vi.fn(async () => ({
      version: '1.0.0',
      name: 'v1.0.0',
      body: '',
      html_url: null,
      published_at: null,
      fetched_at: '2026-01-01T00:00:00Z',
    })),
    refreshRelease: vi.fn(async () => ({ task_id: 't1' })),
    addWorker: vi.fn(async () => ({ hostname: 'w1' })),
    updateWorker: vi.fn(async () => ({})),
    pauseSage: vi.fn(async () => ({ state: 'paused' })),
    resumeSage: vi.fn(async () => ({ state: 'running' })),
  }
})

const UI_ROOT = process.cwd()
const REPO_ROOT = join(UI_ROOT, '..')

// One entry per call, grouped by the control exercised in the admission tests.
const COVERED_MUTATIONS: Record<string, string[]> = {
  ConfirmationButton: [
    'components/DomainCard.vue:deleteDomain',
    'pages/Application/ApplicationHeader.vue:deleteApplication',
    'pages/Application/CancelBuildButton.vue:cancelBuild',
    'pages/Application/ContainerCard.vue:acknowledgeRestore',
    'pages/Application/DeleteContainerButton.vue:deleteContainer',
    'pages/Application/FileCard.vue:deleteApplicationFile',
    'pages/Application/KeptVolumeCard.vue:deleteKeptVolume',
    'pages/Application/StopApplicationButton.vue:stopApplication',
    'pages/Application/StopApplicationButton.vue:stopContainer',
    'pages/Application/VolumeCard.vue:deleteVolume',
    'pages/Applications/DeleteProjectButton.vue:deleteProject',
    'pages/Worker/WorkerContainerCard.vue:deleteContainer',
    'pages/Worker/WorkerHeader.vue:deleteWorker',
    'pages/Worker/WorkerHeader.vue:rebootWorker',
    'pages/Worker/WorkerHeader.vue:repairWorker',
    'pages/Worker/WorkerHeader.vue:resyncWorker',
    'pages/Worker/WorkerKeptData.vue:deleteKeptFolder',
    'pages/Worker/WorkerRegistryCard.vue:cleanWorkerRegistry',
  ],
  BackupRow: [
    'pages/Backup/BackupsItem.vue:deleteBackup',
    'pages/Backup/BackupsItem.vue:updateBackupNote',
  ],
  VolumeBackupRow: [
    'pages/Application/VolumeRestoreDialog.vue:deleteBackup',
    'pages/Application/VolumeRestoreDialog.vue:updateBackupNote',
    'pages/Application/VolumeRestoreDialog.vue:restoreVolumeBackup',
  ],
  CloneDialog: [
    'pages/Application/ApplicationMenu.vue:cloneApplication',
    'pages/Applications/ProjectMenu.vue:cloneProject',
  ],
  DomainDialog: [
    'components/DomainDialog.vue:createDomain',
    'components/DomainDialog.vue:updateDomain',
  ],
  ImportDialog: [
    'pages/Applications/ProjectMenu.vue:importApplication',
    'pages/Applications/ProjectsMenu.vue:importProject',
  ],
  S3ActionsMenu: ['pages/Settings/S3Settings.vue:clearBackups'],
  AddContainerButton: ['pages/Application/AddContainerButton.vue:createContainer'],
  AddVolumeButton: [
    'pages/Application/AddVolumeButton.vue:addBackVolume',
    'pages/Application/AddVolumeButton.vue:createVolume',
  ],
  DeployApplicationButton: [
    'pages/Application/DeployApplicationButton.vue:deployApplication',
    'pages/Application/DeployApplicationButton.vue:deployContainer',
  ],
  EditApplicationButton: ['pages/Application/EditApplicationButton.vue:updateApplication'],
  FileDialog: [
    'pages/Application/FileDialog.vue:createApplicationFile',
    'pages/Application/FileDialog.vue:updateApplicationFile',
  ],
  ResponseHeadersCard: ['pages/Application/ResponseHeadersCard.vue:updateApplication'],
  VolumeBackupButton: ['pages/Application/VolumeBackupButton.vue:createVolumeBackup'],
  VolumeCard: ['pages/Application/VolumeCard.vue:updateVolume'],
  AddApplicationButton: ['pages/Applications/AddApplicationButton.vue:createApplication'],
  AddProjectButton: ['pages/Applications/AddProjectButton.vue:createProject'],
  EditProjectButton: ['pages/Applications/EditProjectButton.vue:updateProject'],
  GlobalEnvDialog: ['pages/Applications/GlobalEnvDialog.vue:updateGlobalEnv'],
  BackupsItem: ['pages/Backup/BackupsItem.vue:restoreBackup'],
  BackupsMenu: [
    'pages/Backup/BackupsMenu.vue:discoverBackups',
    'pages/Backup/BackupsMenu.vue:discoverWorkerBackups',
  ],
  CreateBackupButton: ['pages/Backup/CreateBackupButton.vue:createBackup'],
  SettingsSection: [
    'pages/Settings/SettingsSection.vue:testSetting',
    'pages/Settings/SettingsSection.vue:updateSetting',
  ],
  ReleaseCard: ['pages/Upgrade/ReleaseCard.vue:refreshRelease'],
  EditWorkerButton: ['pages/Worker/EditWorkerButton.vue:updateWorker'],
  AddWorkerButton: ['pages/Workers/AddWorkerButton.vue:addWorker'],
}

function exemptApiPaths(): Set<string> {
  const source = readFileSync(join(REPO_ROOT, 'app', 'api.py'), 'utf8')
  const match = source.match(/_ALLOWED_WHILE_PAUSED\s*=\s*\(([^)]+)\)/)
  if (!match) throw new Error('Could not find _ALLOWED_WHILE_PAUSED in app/api.py')
  return new Set(
    [...match[1]!.matchAll(/['"]([^'"]+)['"]/g)].map(item => item[1]!.replace(/^\/api/, ''))
  )
}

function discoverMutatingApiFunctions(): Set<string> {
  const exempt = exemptApiPaths()
  const apiDir = join(UI_ROOT, 'src', 'services', 'api')
  const found = new Set<string>()
  for (const name of readdirSync(apiDir)) {
    if (!name.endsWith('.ts')) continue
    const source = readFileSync(join(apiDir, name), 'utf8')
    const blocks = source.split(/(?=^export\s)/m)
    for (const block of blocks) {
      const decl = block.match(/^export\s+(?:const\s+|(?:async\s+)?function\s+)(\w+)/)
      if (!decl) continue
      const req = block.match(
        /request(?:<[^>]+>)?\(\s*'(POST|PUT|PATCH|DELETE)'\s*,\s*(?:(['"`])([^'"`]+)\2)?/
      )
      if (!req) continue
      if (req[3] && exempt.has(req[3])) continue
      found.add(decl[1]!)
    }
  }
  return found
}

function vueFiles(dir: string): string[] {
  return readdirSync(dir, { recursive: true, encoding: 'utf8' })
    .filter(path => path.endsWith('.vue') && !path.startsWith(join('components', 'ui')))
    .map(path => join(dir, path))
}

function discoverMutationCallSites(): string[] {
  const mutations = discoverMutatingApiFunctions()
  const srcDir = join(UI_ROOT, 'src')
  const sites: string[] = []
  for (const file of vueFiles(srcDir)) {
    const source = readFileSync(file, 'utf8')
    const rel = relative(srcDir, file)
    // Resolve named imports (including `import { foo as bar } from '@/services/api'`).
    const aliases = new Map<string, string>()
    for (const imp of source.matchAll(/import\s*\{([^}]+)\}\s*from\s*['"]@\/services\/api['"]/g)) {
      for (const part of imp[1]!.split(',')) {
        const cleaned = part.replace(/\btype\s+/, '').trim()
        const pair = cleaned.match(/^(\w+)(?:\s+as\s+(\w+))?$/)
        if (!pair) continue
        if (mutations.has(pair[1]!)) aliases.set(pair[2] ?? pair[1]!, pair[1]!)
      }
    }
    for (const [local, exported] of aliases) {
      for (const _match of source.matchAll(new RegExp(`\\b${local}\\s*\\(`, 'g'))) {
        sites.push(`${rel}:${exported}`)
      }
    }
  }
  return sites.sort()
}

describe('mutation coverage invariant (C1)', () => {
  it('covers every non-exempt mutating API call site in Vue components', () => {
    const discovered = discoverMutationCallSites()
    const registered = Object.values(COVERED_MUTATIONS).flat().sort()
    expect(discovered).toEqual(registered)
  })

  it('maps each caller to itself or a rendered control mounted by an admission test', () => {
    const suite = readFileSync(join(UI_ROOT, 'tests/nonRunningAdmission.test.ts'), 'utf8')
    for (const [owner, sites] of Object.entries(COVERED_MUTATIONS)) {
      const mountPattern = new RegExp(`\\bmount\\(\\s*${owner}\\s*[,)]`)
      if (!mountPattern.test(suite)) {
        const shared = readFileSync(join(UI_ROOT, 'tests/components', owner + '.test.ts'), 'utf8')
        expect(shared).toMatch(mountPattern)
        expect(shared).toContain('itWhileBlocked(')
      }
      for (const site of sites) {
        const caller = site.split(':')[0]!
        if (caller.endsWith(`/${owner}.vue`)) continue
        const source = readFileSync(join(UI_ROOT, 'src', caller), 'utf8')
        expect(source, site).toMatch(new RegExp(`<${owner}\\b`))
      }
    }
  })
})

const onImport = vi.fn(async () => {})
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

function setManagerState(state: api.AppInfo['state'], s3: api.SettingState = 'ok') {
  const store = useAppStore()
  store.info = {
    version: '1.0.0',
    latest_version: null,
    domain: 'example.test',
    name: 'manager',
    ip: '100.64.0.1',
    start_time: '2026-01-01T00:00:00Z',
    state,
    restoring_from: null,
    database: null,
    migration: null,
    settings: {
      tailscale: {
        state: 'ok',
        message: null,
        task_id: null,
        checked_at: null,
        details: null,
        testing: false,
        channels: null,
      },
      cloudflare: {
        state: 'ok',
        message: null,
        task_id: null,
        checked_at: null,
        details: null,
        testing: false,
        channels: null,
      },
      s3: {
        state: s3,
        message: null,
        task_id: null,
        checked_at: null,
        details: null,
        testing: false,
        channels: null,
      },
      notifications: {
        state: 'ok',
        message: null,
        task_id: null,
        checked_at: null,
        details: null,
        testing: false,
        channels: null,
      },
    },
  }
  store.workers = [worker('w1', 'online', { builds: true }), worker('w2', 'online')]
  return store
}

const sampleVolume: api.Volume = {
  id: 'v1',
  name: 'data',
  path: '/data',
  backup_schedule: null,
  backup_command: null,
  restore_command: null,
  created_at: '2026-01-01T00:00:00',
  updated_at: '2026-01-01T00:00:00',
}

const sampleApplication: api.Application = {
  id: 1,
  name: 'web',
  label: 'Web',
  description: null,
  type: 'docker',
  image: 'nginx:latest',
  repo: null,
  path: null,
  command: null,
  env: null,
  args: null,
  build_secrets: null,
  health_check: null,
  memory_limit_mb: null,
  cpu_limit: null,
  emergency_mode: false,
  response_headers: { defaults: { 'X-Frame-Options': 'DENY' }, changes: {}, own_allowed: [] },
  project: { name: 'demo', label: 'Demo' },
  containers: [
    container({
      id: 'c1',
      view: { headline: 'inactive', config: 'current', reason: null, detail: null },
      target: deployedTarget('stopped'),
    }),
  ],
  volumes: [sampleVolume],
  files: [],
  kept_volumes: [],
  latest_build: null,
  active_count: 0,
  container_count: 1,
  created_at: '2026-01-01T00:00:00',
  updated_at: '2026-01-01T00:00:00',
}

const sampleProject: api.Project = {
  name: 'demo',
  label: 'Demo',
  description: null,
  env: null,
  application_count: 1,
  created_at: '2026-01-01T00:00:00',
  updated_at: '2026-01-01T00:00:00',
}

const sampleBackup: api.Backup = {
  id: 'b1',
  s3_path: 'base/backups/b1.db.enc',
  status: 'succeeded',
  deleting: false,
  saving_note: false,
  automatic: false,
  note: null,
  reason: null,
  release: '1.0.0',
  source_volume_name: 'data',
  worker_hostname: 'w1',
  restore_refusal: null,
  created_at: '2026-01-01T12:00:00',
} as api.Backup

const findButton = (wrapper: ReturnType<typeof mount>, text: string) =>
  wrapper.findAll('button').find(button => button.text().trim() === text)!

beforeEach(() => {
  vi.clearAllMocks()
})

describe('non-running admission across controls and dialogs (T7)', () => {
  it('blocks DeployApplicationButton during paused and stopping, and recovers on running', async () => {
    const store = setManagerState('paused')
    const wrapper = mount(DeployApplicationButton, {
      props: { application: sampleApplication, loadApplication: vi.fn(async () => {}) },
    })

    expect(findButton(wrapper, 'Deploy all').attributes('disabled')).toBeDefined()
    expect(wrapper.findComponent({ name: 'ActionButton' }).props('reason')).toBe('Sage is paused.')
    await findButton(wrapper, 'Deploy all').trigger('click')
    expect(api.deployApplication).not.toHaveBeenCalled()

    store.setState('stopping')
    await flushPromises()
    expect(wrapper.findComponent({ name: 'ActionButton' }).props('reason')).toBe(
      'Sage is stopping.'
    )

    store.setState('running')
    await flushPromises()
    expect(findButton(wrapper, 'Deploy all').attributes('disabled')).toBeUndefined()
  })

  it.each([
    [
      'AddContainerButton',
      async () => {
        const wrapper = mount(AddContainerButton, {
          props: { application: sampleApplication, loadApplication: vi.fn(async () => {}) },
          global: { stubs: dialogStubs },
        })
        await findButton(wrapper, 'Add Container').trigger('click')
        return wrapper
      },
      'Add',
      () => api.createContainer,
    ],
    [
      'AddVolumeButton',
      async () => {
        const wrapper = mount(AddVolumeButton, {
          props: { application: sampleApplication, loadApplication: vi.fn(async () => {}) },
          global: { stubs: dialogStubs },
        })
        await wrapper.get('#volume-name').setValue('data')
        await wrapper.get('#volume-path').setValue('/data')
        return wrapper
      },
      'Add',
      () => api.createVolume,
    ],
    [
      'EditApplicationButton',
      () =>
        mount(EditApplicationButton, {
          props: { application: sampleApplication, loadApplication: vi.fn(async () => {}) },
          global: { stubs: dialogStubs },
        }),
      'Save',
      () => api.updateApplication,
    ],
    [
      'FileDialog',
      () =>
        mount(FileDialog, {
          props: {
            open: true,
            application: sampleApplication,
            file: {
              id: 'f1',
              path: '/etc/app.conf',
              content: 'a=1',
              created_at: '2026-01-01T00:00:00',
              updated_at: '2026-01-01T00:00:00',
            },
            loadApplication: vi.fn(async () => {}),
          },
          global: { stubs: dialogStubs },
        }),
      'Save',
      () => api.updateApplicationFile,
    ],
    [
      'ResponseHeadersCard',
      () =>
        mount(ResponseHeadersCard, {
          props: { application: sampleApplication, loadApplication: vi.fn(async () => {}) },
          global: { stubs: dialogStubs },
        }),
      'Save',
      () => api.updateApplication,
    ],
    [
      'VolumeCard edit dialog',
      async () => {
        const wrapper = mount(VolumeCard, {
          props: {
            application: sampleApplication,
            volume: sampleVolume,
            loadApplication: vi.fn(async () => {}),
          },
          global: {
            stubs: {
              ...dialogStubs,
              ConfirmationButton: true,
              VolumeBackupButton: true,
              VolumeRestoreDialog: true,
            },
          },
        })
        await wrapper.get('[aria-label="Edit"]').trigger('click')
        return wrapper
      },
      'Save',
      () => api.updateVolume,
    ],
    [
      'AddApplicationButton',
      () =>
        mount(AddApplicationButton, {
          props: { project: sampleProject },
          global: { stubs: dialogStubs },
        }),
      'Create',
      () => api.createApplication,
    ],
    [
      'AddProjectButton',
      () => mount(AddProjectButton, { global: { stubs: dialogStubs } }),
      'Create',
      () => api.createProject,
    ],
    [
      'EditProjectButton',
      () =>
        mount(EditProjectButton, {
          props: { project: sampleProject },
          global: { stubs: dialogStubs },
        }),
      'Save',
      () => api.updateProject,
    ],
    [
      'GlobalEnvDialog',
      () =>
        mount(GlobalEnvDialog, {
          props: { open: true },
          global: { stubs: dialogStubs },
        }),
      'Save',
      () => api.updateGlobalEnv,
    ],
    [
      'ImportDialog',
      async () => {
        const wrapper = mount(ImportDialog, {
          props: { open: true, title: 'Import', kind: 'project', onImport },
          global: { stubs: dialogStubs },
        })
        const picker = wrapper.get('[data-import-file]')
        const file = new File(['{"project":{"label":"Demo"}}'], 'demo.json')
        Object.defineProperty(picker.element, 'files', { value: [file] })
        await picker.trigger('change')
        await flushPromises()
        return wrapper
      },
      'Import',
      () => onImport,
    ],
    [
      'AddWorkerButton',
      () => mount(AddWorkerButton, { global: { stubs: dialogStubs } }),
      'Add',
      () => api.addWorker,
    ],
    [
      'EditWorkerButton',
      () =>
        mount(EditWorkerButton, {
          props: {
            worker: {
              ...worker('w1'),
              containers: [],
              removal_refusal: null,
              platform_backup: null,
            } as unknown as api.Worker,
            loadWorkerStatus: vi.fn(async () => {}),
          },
          global: { stubs: dialogStubs },
        }),
      'Save',
      () => api.updateWorker,
    ],
  ])(
    'keeps %s read-only during paused and stopping, and recovers on running',
    async (_, render, submitText, spy) => {
      const store = setManagerState('running')
      const wrapper = await render()
      await flushPromises()
      const submit = findButton(wrapper, submitText)
      expect(submit.attributes('disabled')).toBeUndefined()
      const show = wrapper.find('button[aria-label="Show"]')
      for (const state of ['paused', 'stopping'] as const) {
        store.setState(state)
        await flushPromises()
        if (show.exists()) {
          expect(show.element.closest('fieldset[disabled]')).toBeNull()
          expect(show.attributes('disabled')).toBeUndefined()
          for (const field of wrapper.findAll('textarea, input:not([type=hidden])')) {
            expect(field.attributes('readonly')).toBeDefined()
          }
        } else {
          expect(wrapper.get('fieldset').attributes('disabled')).toBeDefined()
        }
        expect(wrapper.text()).toContain(`Sage is ${state}.`)
        expect(submit.attributes('disabled')).toBeDefined()
        await submit.trigger('click')
        expect(spy()).not.toHaveBeenCalled()
      }
      store.setState('running')
      await flushPromises()
      expect(wrapper.get('fieldset').attributes('disabled')).toBeUndefined()
      expect(wrapper.find('[readonly]').exists()).toBe(false)
      expect(submit.attributes('disabled')).toBeUndefined()
      expect(wrapper.text()).not.toContain('Sage is stopping.')
    }
  )

  itWhileBlocked(
    'blocks backup actions, S3 clear, settings and release refresh while %s, keeping reads available',
    async state => {
      const store = setManagerState(state)

      const volBackup = mount(VolumeBackupButton, {
        props: {
          application: sampleApplication,
          volume: sampleVolume,
          loadApplication: vi.fn(async () => {}),
        },
        global: { stubs: dialogStubs },
      })
      expect(volBackup.findComponent({ name: 'ActionButton' }).props('reason')).toBe(
        `Sage is ${state}.`
      )
      expect(findButton(volBackup, 'Back up').attributes('disabled')).toBeDefined()
      await volBackup.get('form').trigger('submit')
      expect(api.createVolumeBackup).not.toHaveBeenCalled()

      const volRow = mount(VolumeBackupRow, {
        props: {
          application: sampleApplication,
          volume: sampleVolume,
          backup: sampleBackup,
          restoring: true,
          editingNote: false,
          isRestoring: false,
          onDelete: vi.fn(async () => {}),
          onSaveNote: vi.fn(async () => {}),
        },
        global: { stubs: menuStubs },
      })
      expect(volRow.get('[data-restore-reason]').text()).toBe(`Sage is ${state}.`)
      expect(findButton(volRow, 'Restore here').attributes('disabled')).toBeDefined()
      expect(volRow.get('[data-edit-note]').attributes('disabled')).toBeDefined()
      expect(volRow.get('[data-delete]').attributes('disabled')).toBeDefined()
      expect(volRow.get('[data-download]').attributes('disabled')).toBeUndefined()

      const backupItem = mount(BackupsItem, {
        props: {
          backup: { ...sampleBackup, worker_hostname: null },
          loadBackups: vi.fn(async () => {}),
        },
        global: { stubs: menuStubs },
      })
      expect(backupItem.get('[data-restore]').attributes('disabled')).toBeDefined()
      expect(backupItem.get('[data-restore]').text()).toContain(`Sage is ${state}.`)
      expect(findButton(backupItem, 'Download').attributes('disabled')).toBeUndefined()

      const backupsMenu = mount(BackupsMenu, {
        props: { status: { configured: false } as api.BackupStatus },
        global: { stubs: menuStubs },
      })
      expect(backupsMenu.get('[data-discover-backups]').attributes('disabled')).toBeDefined()
      expect(backupsMenu.get('[data-discover-backups]').text()).toContain(`Sage is ${state}.`)
      expect(backupsMenu.get('[data-look-on-workers]').attributes('disabled')).toBeDefined()
      expect(backupsMenu.get('[data-look-on-workers]').text()).toContain(`Sage is ${state}.`)

      const createBackupBtn = mount(CreateBackupButton, {
        props: { status: null },
        global: { stubs: dialogStubs },
      })
      expect(createBackupBtn.findComponent({ name: 'ActionButton' }).props('reason')).toBe(
        `Sage is ${state}.`
      )
      expect(createBackupBtn.get('button[type="submit"]').attributes('disabled')).toBeDefined()
      await createBackupBtn.get('form').trigger('submit')
      expect(api.createBackup).not.toHaveBeenCalled()

      const s3Menu = mount(S3ActionsMenu, {
        props: {
          configured: true,
          clearing: false,
          saved: { endpoint: 'https://s3.example.test', bucket: 'b', path: '' },
          onClear: vi.fn(async () => {}),
        },
        global: { stubs: menuStubs },
      })
      expect(s3Menu.get('[data-delete-backups]').attributes('disabled')).toBeDefined()
      expect(s3Menu.get('[data-delete-backups]').text()).toContain(`Sage is ${state}.`)

      store.setState('running')
      const settings = mount(SettingsSection, {
        props: {
          title: 'S3',
          description: 'Backups',
          section: 's3',
          fields: [
            { key: 'endpoint', label: 'Endpoint' },
            { key: 'secret_key', label: 'Secret', secret: true },
          ],
        },
      })
      await flushPromises()
      await settings.get('#s3-endpoint').setValue('https://other.example.test')
      expect(findButton(settings, 'Save changes').attributes('disabled')).toBeUndefined()
      store.setState(state)
      await flushPromises()
      expect(settings.get('#s3-endpoint').attributes('readonly')).toBeDefined()
      expect(settings.get('#s3-secret-key').attributes('readonly')).toBeDefined()
      await settings.get('[aria-label="Show"]').trigger('click')
      expect(settings.find('[aria-label="Hide"]').exists()).toBe(true)
      expect(settings.get('fieldset').attributes('disabled')).toBeUndefined()
      expect(findButton(settings, 'Test').attributes('disabled')).toBeDefined()
      expect(findButton(settings, 'Save changes').attributes('disabled')).toBeDefined()

      const release = mount(ReleaseCard)
      expect(findButton(release, 'Check for updates').attributes('disabled')).toBeDefined()
      expect(release.findComponent({ name: 'ActionButton' }).props('reason')).toBe(
        `Sage is ${state}.`
      )
      await findButton(release, 'Check for updates').trigger('click')
      expect(api.refreshRelease).not.toHaveBeenCalled()

      // Exempt: Resume stays enabled while paused.
      const banner = mount(PausedBanner, {
        global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
      })
      if (state === 'paused')
        expect(findButton(banner, 'Resume').attributes('disabled')).toBeUndefined()

      store.setState('running')
      await flushPromises()
      expect(findButton(release, 'Check for updates').attributes('disabled')).toBeUndefined()
      expect(settings.get('#s3-endpoint').attributes('readonly')).toBeUndefined()
      expect(findButton(settings, 'Save changes').attributes('disabled')).toBeUndefined()
      expect(findButton(settings, 'Test').attributes('disabled')).toBeUndefined()
      expect(findButton(volBackup, 'Back up').attributes('disabled')).toBeUndefined()
      expect(findButton(volRow, 'Restore here').attributes('disabled')).toBeUndefined()
      expect(volRow.get('[data-edit-note]').attributes('disabled')).toBeUndefined()
      expect(volRow.get('[data-delete]').attributes('disabled')).toBeUndefined()
      expect(backupItem.get('[data-restore]').attributes('disabled')).toBeUndefined()
      expect(backupsMenu.get('[data-discover-backups]').attributes('disabled')).toBeUndefined()
      expect(createBackupBtn.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
      expect(s3Menu.get('[data-delete-backups]').attributes('disabled')).toBeUndefined()
    }
  )
})

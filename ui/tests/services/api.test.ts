import { readFileSync } from 'node:fs'
import ts from 'typescript'
import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest'
import * as api from '@/services/api'

let fetchMock: Mock

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

// The method, the path, the query parameters and the body of the last call.
function lastCall() {
  const [url, init] = fetchMock.mock.lastCall as [string, RequestInit]
  const parsed = new URL(url, 'http://manager.test')
  return {
    method: init.method,
    path: parsed.pathname,
    params: Object.fromEntries(parsed.searchParams),
    body: init.body === undefined ? undefined : JSON.parse(init.body as string),
  }
}

beforeEach(() => {
  fetchMock = vi.fn().mockResolvedValue(reply({}))
  vi.stubGlobal('fetch', fetchMock)
})

describe('the requests a container refuses', () => {
  const container = (
    live: api.ContainerOperation | null,
    queued: api.ContainerOperation[] = [],
    headline: api.ContainerHeadline = 'active'
  ) =>
    ({
      live,
      queued: queued.map(operation => ({ operation, task_id: 't1', after: null })),
      view: { headline, config: 'current', reason: null, detail: null },
    }) as api.Container

  // Whether it refuses a Stop, and whether it refuses a Deploy, a backup and a restore.
  it.each([
    ['nothing runs or waits', container(null), false, false],
    ['a request waits its turn', container(null, ['deploy']), false, false],
    ['an automatic backup runs', container('backup_automatic'), false, false],
    ['a start after reboot runs', container('reboot_start', [], 'starting'), false, false],
    ['a backup runs', container('backup', [], 'backup'), false, true],
    ['one of its own operations runs', container('deploy', [], 'deploying'), false, true],
    ['a restore runs', container('restore', [], 'restoring'), false, true],
    ['Sage recovers it', container(null, [], 'recovering'), false, true],
    ['a Stop runs', container('stop', [], 'stopping'), false, true],
    [
      'a Stop waits behind the running Deploy it cancels',
      container('deploy', ['stop'], 'deploying'),
      false,
      true,
    ],
    ['a failed Stop waits to be asked again', container(null, [], 'stopping'), false, true],
    ['a Delete runs', container('delete', [], 'deleting'), true, true],
    ['a forced Delete runs', container('force_delete', [], 'deleting'), true, true],
    ['a forced Delete waits', container('deploy', ['force_delete'], 'deploying'), true, true],
    [
      'a Delete waits behind the running Deploy it cancels',
      container('deploy', ['delete'], 'deploying'),
      true,
      true,
    ],
    ['a failed Delete waits to be asked again', container(null, [], 'deleting'), true, true],
  ])('when %s: a Stop %s, the others %s', (_name, value, stop, others) => {
    expect(api.refuses(value, 'stop')).toBe(stop)
    for (const request of ['deploy', 'backup', 'restore'] as const) {
      expect(api.refuses(value, request)).toBe(others)
    }
  })

  it.each([
    ['nothing runs or waits', container(null), null, null],
    ['an automatic backup runs', container('backup_automatic'), null, null],
    [
      'one of its own operations runs',
      container('deploy', [], 'deploying'),
      null,
      'busy with another action',
    ],
    ['Sage recovers it', container(null, [], 'recovering'), null, 'being recovered'],
    [
      'a restore may have replaced only part of a volume',
      { ...container(null, [], 'error'), restore_incident: 'r1' },
      null,
      'awaiting acknowledgement of an incomplete restore',
    ],
    [
      'a Stop waits behind a Deploy',
      container('deploy', ['stop'], 'deploying'),
      null,
      'being stopped',
    ],
    [
      'a Delete waits behind a Deploy',
      container('deploy', ['delete'], 'deploying'),
      'being deleted',
      'being deleted',
    ],
  ])('says why when %s: a Stop %j, the others %j', (_name, value, stop, others) => {
    expect(api.refusal(value, 'stop')).toBe(stop)
    for (const request of ['deploy', 'backup', 'restore'] as const) {
      expect(api.refusal(value, request)).toBe(others)
    }
  })
})

describe('a restore into a volume', () => {
  const volume = (backup_command: string | null, restore_command: string | null) =>
    ({ backup_command, restore_command }) as api.Volume

  it.each([
    ['without a backup command', ['stopped'], false, volume(null, null)],
    ['with a backup command', ['running', 'stopped'], true, volume('pg_dump', null)],
    ['with a restore command', ['running'], true, volume('pg_dump', 'psql')],
  ])('%s goes into a container that is %j', (_name, states, live, value) => {
    expect(api.restoreRule(value)).toEqual(states)
    expect(api.backsUpLive(value)).toBe(live)
  })

  it.each([
    ['active', null, 'running'],
    ['error', 'unhealthy', 'running'],
    ['inactive', null, 'stopped'],
    ['error', 'unexpected_exit', null],
    ['deploying', null, null],
    ['starting', null, null],
  ] as const)('takes a container %s (%s) as %s', (headline, reason, state) => {
    expect(api.settledState({ headline, reason, config: 'current', detail: null })).toBe(state)
  })
})

const APP = '/api/projects/demo/applications/web'

// Each call: what it is given, and the method, path, query and body it sends.
const CALLS: Array<[string, () => Promise<unknown>, string, string, object, unknown]> = [
  ['fetchAppInfo', () => api.fetchAppInfo(), 'GET', '/api', {}, undefined],
  ['fetchRelease', () => api.fetchRelease(), 'GET', '/api/release', {}, undefined],
  ['refreshRelease', () => api.refreshRelease(), 'POST', '/api/release/refresh', {}, undefined],
  ['fetchHomeSummary', () => api.fetchHomeSummary(), 'GET', '/api/summary', {}, undefined],
  ['fetchMigrations', () => api.fetchMigrations(), 'GET', '/api/migrations', {}, undefined],
  ['fetchWorkers', () => api.fetchWorkers(), 'GET', '/api/workers/', {}, undefined],
  ['fetchWorker', () => api.fetchWorker('w1'), 'GET', '/api/workers/w1', {}, undefined],
  [
    'addWorker',
    () => api.addWorker({ host: '100.64.0.2', tag: 'eu1', pool: 'eu' }),
    'POST',
    '/api/workers/',
    {},
    { host: '100.64.0.2', tag: 'eu1', pool: 'eu' },
  ],
  [
    'updateWorker',
    () => api.updateWorker('w1', { tag: 'eu1', pool: 'eu' }),
    'PUT',
    '/api/workers/w1',
    {},
    { tag: 'eu1', pool: 'eu' },
  ],
  ['rebootWorker', () => api.rebootWorker('w1'), 'POST', '/api/workers/w1/reboot', {}, undefined],
  ['repairWorker', () => api.repairWorker('w1'), 'POST', '/api/workers/w1/repair', {}, undefined],
  ['resyncWorker', () => api.resyncWorker('w1'), 'POST', '/api/workers/w1/resync', {}, undefined],
  ['deleteWorker', () => api.deleteWorker('w1'), 'DELETE', '/api/workers/w1', {}, undefined],
  ['fetchGlobalEnv', () => api.fetchGlobalEnv(), 'GET', '/api/env/', {}, undefined],
  [
    'updateGlobalEnv',
    () => api.updateGlobalEnv({ env: 'A=1' }),
    'PUT',
    '/api/env/',
    {},
    { env: 'A=1' },
  ],
  ['fetchProjects', () => api.fetchProjects(), 'GET', '/api/projects/', {}, undefined],
  ['fetchProject', () => api.fetchProject('demo'), 'GET', '/api/projects/demo', {}, undefined],
  [
    'cloneProject',
    () => api.cloneProject('demo', { label: 'Copy', applications: ['web'] }),
    'POST',
    '/api/projects/demo/clone',
    {},
    { label: 'Copy', applications: ['web'] },
  ],
  [
    'cloneApplication',
    () => api.cloneApplication('demo', 'web', { label: 'Copy', project: 'other' }),
    'POST',
    `${APP}/clone`,
    {},
    { label: 'Copy', project: 'other' },
  ],
  [
    'importProject',
    () => api.importProject({ label: 'Copy', file: { kind: 'project' } }),
    'POST',
    '/api/projects/import',
    {},
    { label: 'Copy', file: { kind: 'project' } },
  ],
  [
    'importApplication',
    () => api.importApplication('demo', { label: 'Copy', file: { kind: 'application' } }),
    'POST',
    '/api/projects/demo/applications/import',
    {},
    { label: 'Copy', file: { kind: 'application' } },
  ],
  [
    'createProject',
    () => api.createProject({ label: 'Demo' }),
    'POST',
    '/api/projects/',
    {},
    { label: 'Demo' },
  ],
  [
    'updateProject',
    () => api.updateProject('demo', { env: null }),
    'PUT',
    '/api/projects/demo',
    {},
    { env: null },
  ],
  ['deleteProject', () => api.deleteProject('demo'), 'DELETE', '/api/projects/demo', {}, undefined],
  ['fetchApplication', () => api.fetchApplication('demo', 'web'), 'GET', APP, {}, undefined],
  [
    'createApplication',
    () => api.createApplication('demo', { label: 'Web' }),
    'POST',
    '/api/projects/demo/applications/',
    {},
    { label: 'Web' },
  ],
  [
    'updateApplication',
    () => api.updateApplication('demo', 'web', { image: 'nginx' }),
    'PUT',
    APP,
    {},
    { image: 'nginx' },
  ],
  ['deleteApplication', () => api.deleteApplication('demo', 'web'), 'DELETE', APP, {}, undefined],
  [
    'deployApplication',
    () => api.deployApplication('demo', 'web'),
    'POST',
    `${APP}/deploy`,
    {},
    undefined,
  ],
  [
    'stopApplication',
    () => api.stopApplication('demo', 'web'),
    'POST',
    `${APP}/stop`,
    {},
    undefined,
  ],
  [
    'fetchApplicationMetrics',
    () => api.fetchApplicationMetrics('demo', 'web', '24h'),
    'GET',
    `${APP}/metrics`,
    { period: '24h' },
    undefined,
  ],
  [
    'createContainer',
    () => api.createContainer('demo', 'web', { worker: 'w1' }),
    'POST',
    `${APP}/containers/`,
    {},
    { worker: 'w1' },
  ],
  [
    'deployContainer',
    () => api.deployContainer('demo', 'web', 'c1'),
    'POST',
    `${APP}/containers/c1/deploy`,
    {},
    undefined,
  ],
  [
    'stopContainer',
    () => api.stopContainer('demo', 'web', 'c1'),
    'POST',
    `${APP}/containers/c1/stop`,
    {},
    undefined,
  ],
  [
    'acknowledgeRestore',
    () => api.acknowledgeRestore('demo', 'web', 'c1', 'r1'),
    'POST',
    `${APP}/containers/c1/acknowledge-restore`,
    {},
    { incident: 'r1' },
  ],
  [
    'deleteContainer',
    () => api.deleteContainer('demo', 'web', 'c1'),
    'DELETE',
    `${APP}/containers/c1`,
    {},
    undefined,
  ],
  [
    'deleteContainer, forced',
    () => api.deleteContainer('demo', 'web', 'c1', true),
    'DELETE',
    `${APP}/containers/c1`,
    { force: 'true' },
    undefined,
  ],
  [
    'createVolume',
    () => api.createVolume('demo', 'web', { name: 'data', path: '/data' }),
    'POST',
    `${APP}/volumes/`,
    {},
    { name: 'data', path: '/data' },
  ],
  [
    'updateVolume',
    () => api.updateVolume('demo', 'web', 'data', { backup_schedule: null }),
    'PUT',
    `${APP}/volumes/data`,
    {},
    { backup_schedule: null },
  ],
  [
    'deleteVolume',
    () => api.deleteVolume('demo', 'web', 'data'),
    'DELETE',
    `${APP}/volumes/data`,
    {},
    undefined,
  ],
  [
    'createApplicationFile',
    () => api.createApplicationFile('demo', 'web', { path: '/etc/app.conf', content: 'a\n' }),
    'POST',
    `${APP}/files/`,
    {},
    { path: '/etc/app.conf', content: 'a\n' },
  ],
  [
    'updateApplicationFile',
    () => api.updateApplicationFile('demo', 'web', 'f1', { content: 'b' }),
    'PUT',
    `${APP}/files/f1`,
    {},
    { content: 'b' },
  ],
  [
    'deleteApplicationFile',
    () => api.deleteApplicationFile('demo', 'web', 'f1'),
    'DELETE',
    `${APP}/files/f1`,
    {},
    undefined,
  ],
  ['fetchDomains', () => api.fetchDomains(), 'GET', '/api/domains/', {}, undefined],
  [
    'createDomain',
    () => api.createDomain({ name: 'web', type: 'public', port: 80, container: 'c1' }),
    'POST',
    '/api/domains/',
    {},
    { name: 'web', type: 'public', port: 80, container: 'c1' },
  ],
  [
    'updateDomain',
    () => api.updateDomain('d1', { port: 8080 }),
    'PUT',
    '/api/domains/d1',
    {},
    { port: 8080 },
  ],
  ['deleteDomain', () => api.deleteDomain('d1'), 'DELETE', '/api/domains/d1', {}, undefined],
  ['fetchSetting', () => api.fetchSetting('s3'), 'GET', '/api/settings/s3', {}, undefined],
  [
    'updateSetting',
    () => api.updateSetting('s3', { bucket: 'b', path: null }),
    'PUT',
    '/api/settings/s3',
    {},
    { value: { bucket: 'b', path: null } },
  ],
  [
    'testSetting',
    () => api.testSetting('notifications', { discord: 'https://hooks.example.test' }),
    'POST',
    '/api/settings/notifications/test',
    {},
    { value: { discord: 'https://hooks.example.test' } },
  ],
  ['pauseSage', () => api.pauseSage(), 'POST', '/api/settings/pause', {}, undefined],
  ['resumeSage', () => api.resumeSage(), 'POST', '/api/settings/resume', {}, undefined],
  [
    'fetchWorkerMetrics, the hour by default',
    () => api.fetchWorkerMetrics('w1'),
    'GET',
    '/api/workers/w1/metrics',
    { period: '1h' },
    undefined,
  ],
  [
    'fetchWorkerMetrics, a period',
    () => api.fetchWorkerMetrics('w1', '1w'),
    'GET',
    '/api/workers/w1/metrics',
    { period: '1w' },
    undefined,
  ],
  [
    'fetchApplicationLogs, with no filter',
    () => api.fetchApplicationLogs('demo', 'web'),
    'GET',
    '/api/projects/demo/applications/web/logs',
    {},
    undefined,
  ],
  [
    'fetchApplicationLogs, with only the filters that are set',
    () =>
      api.fetchApplicationLogs('demo', 'web', {
        hostname: 'w1',
        search: 'a&b=c d',
        from_ts: '',
        to_ts: '2026-10-24T10:00:00Z',
        after_id: 42,
      }),
    'GET',
    '/api/projects/demo/applications/web/logs',
    { hostname: 'w1', search: 'a&b=c d', to_ts: '2026-10-24T10:00:00Z', after_id: '42' },
    undefined,
  ],
  [
    'fetchRequests, with no filter',
    () => api.fetchRequests(),
    'GET',
    '/api/requests/',
    {},
    undefined,
  ],
  [
    'fetchRequests, with only the filters that are set',
    () =>
      api.fetchRequests({
        worker: 'w1',
        status: '5xx',
        path: '',
        routed: true,
        from_ts: '2026-10-24T10:00:00.000Z',
      }),
    'GET',
    '/api/requests/',
    { worker: 'w1', status: '5xx', routed: 'true', from_ts: '2026-10-24T10:00:00.000Z' },
    undefined,
  ],
  [
    'fetchNotifications, with no window',
    () => api.fetchNotifications(),
    'GET',
    '/api/notifications/',
    {},
    undefined,
  ],
  [
    'fetchNotifications, with a limit and a window',
    () => api.fetchNotifications({ limit: 25, from_ts: '2026-10-24T10:00:00.123456', to_ts: null }),
    'GET',
    '/api/notifications/',
    { limit: '25', from_ts: '2026-10-24T10:00:00.123456' },
    undefined,
  ],
  ['fetchTasks', () => api.fetchTasks(), 'GET', '/api/tasks/', {}, undefined],
  [
    'fetchApplicationBuilds',
    () => api.fetchApplicationBuilds('demo', 'web'),
    'GET',
    '/api/projects/demo/applications/web/builds',
    {},
    undefined,
  ],
  [
    'cancelBuild',
    () => api.cancelBuild('demo', 'web', 'b1'),
    'POST',
    '/api/projects/demo/applications/web/builds/b1/cancel',
    {},
    undefined,
  ],
  ['fetchTaskHistory', () => api.fetchTaskHistory(), 'GET', '/api/tasks/history', {}, undefined],
  [
    'fetchTaskHistory, filtered, the newest 100',
    () =>
      api.fetchTaskHistory({
        name: 'deploy',
        scope: 'app',
        executor: '',
        from_ts: '2026-01-01T12:00:00.000Z',
        limit: 100,
      }),
    'GET',
    '/api/tasks/history',
    {
      name: 'deploy',
      scope: 'app',
      from_ts: '2026-01-01T12:00:00.000Z',
      limit: '100',
    },
    undefined,
  ],
  [
    'fetchTaskHistoryFilters',
    () => api.fetchTaskHistoryFilters(),
    'GET',
    '/api/tasks/history/filters',
    {},
    undefined,
  ],
  [
    'fetchTaskLogs',
    () => api.fetchTaskLogs('abc12345'),
    'GET',
    '/api/tasks/abc12345/logs',
    {},
    undefined,
  ],
  [
    'fetchTaskLogs, after a line',
    () => api.fetchTaskLogs('abc12345', 42),
    'GET',
    '/api/tasks/abc12345/logs',
    { after_id: '42' },
    undefined,
  ],
  ['fetchBackups', () => api.fetchBackups(), 'GET', '/api/backups/', {}, undefined],
  [
    'fetchBackupStatus',
    () => api.fetchBackupStatus(),
    'GET',
    '/api/backups/platform_backup_status',
    {},
    undefined,
  ],
  ['createBackup', () => api.createBackup(), 'POST', '/api/backups/', {}, undefined],
  [
    'createBackup, with a note',
    () => api.createBackup('Before upgrade'),
    'POST',
    '/api/backups/',
    {},
    { note: 'Before upgrade' },
  ],
  [
    'updateBackupNote',
    () => api.updateBackupNote('b7', 'Pinned'),
    'PUT',
    '/api/backups/b7',
    {},
    { note: 'Pinned' },
  ],
  ['discoverBackups', () => api.discoverBackups(), 'POST', '/api/backups/discover', {}, undefined],
  [
    'discoverWorkerBackups',
    () => api.discoverWorkerBackups(),
    'POST',
    '/api/backups/discover/workers',
    {},
    undefined,
  ],
  [
    'clearBackups',
    () => api.clearBackups({ endpoint: 'https://storage.test', bucket: 'sage', path: '/' }),
    'POST',
    '/api/backups/clear',
    {},
    { endpoint: 'https://storage.test', bucket: 'sage', path: '/' },
  ],
  ['deleteBackup', () => api.deleteBackup('b7'), 'DELETE', '/api/backups/b7', {}, undefined],
  [
    'deleteVolumeBackup',
    () => api.deleteVolumeBackup('demo', 'web', 'data', 'b7'),
    'DELETE',
    '/api/projects/demo/applications/web/volumes/data/backups/b7',
    {},
    undefined,
  ],
  [
    'restoreBackup',
    () => api.restoreBackup('b7'),
    'POST',
    '/api/backups/b7/restore',
    {},
    undefined,
  ],
  [
    'fetchVolumeBackups',
    () => api.fetchVolumeBackups('demo', 'web', 'data'),
    'GET',
    `${APP}/volumes/data/backups/`,
    {},
    undefined,
  ],
  [
    'createVolumeBackup',
    () => api.createVolumeBackup('demo', 'web', 'data'),
    'POST',
    `${APP}/volumes/data/backups/`,
    {},
    undefined,
  ],
  [
    'createVolumeBackup, with a note',
    () => api.createVolumeBackup('demo', 'web', 'data', 'Pre-fix'),
    'POST',
    `${APP}/volumes/data/backups/`,
    {},
    { note: 'Pre-fix' },
  ],
  [
    'updateVolumeBackupNote',
    () => api.updateVolumeBackupNote('demo', 'web', 'data', 'b7', null),
    'PUT',
    `${APP}/volumes/data/backups/b7`,
    {},
    { note: null },
  ],
  [
    'restoreVolumeBackup',
    () => api.restoreVolumeBackup('demo', 'web', 'data', 'b7', 'c1', 'logs'),
    'POST',
    `${APP}/volumes/data/backups/b7/restore`,
    {},
    { container: 'c1', volume: 'logs' },
  ],
  [
    'restoreVolumeBackup, from another volume',
    () =>
      api.restoreVolumeBackup('demo', 'web', 'data', 'b7', 'c1', 'data', {
        project: 'ops',
        application: 'postgres',
        volume: 'pgdata',
      }),
    'POST',
    `${APP}/volumes/data/backups/b7/restore`,
    {},
    {
      container: 'c1',
      volume: 'data',
      source: { project: 'ops', application: 'postgres', volume: 'pgdata' },
    },
  ],
  [
    'fetchContainerEvents',
    () => api.fetchContainerEvents('demo', 'web', 'c1', 7, 50),
    'GET',
    `${APP}/containers/c1/events`,
    { after_id: '7', limit: '50' },
    undefined,
  ],
  [
    'fetchWorkerEvents',
    () => api.fetchWorkerEvents('w1', 7, 50),
    'GET',
    '/api/workers/w1/events',
    { after_id: '7', limit: '50' },
    undefined,
  ],
  [
    'cleanWorkerRegistry',
    () => api.cleanWorkerRegistry('w1'),
    'POST',
    '/api/workers/w1/registry/cleanup',
    {},
    undefined,
  ],
]

describe('every call', () => {
  it('declares the response keys returned directly by the manager routes', () => {
    // The backend verifies the same fixture against the mounted routes. CALLS exercises the
    // actual paths, including those constructed by the shared application and volume helpers.
    const routes: Record<string, string[]> = JSON.parse(
      readFileSync('../app/tests/routes/response_keys.json', 'utf8')
    )
    const program = ts.createProgram(['src/services/api/index.ts'], {
      paths: { '@/*': ['./src/*'] },
      types: [],
      strict: true,
      target: ts.ScriptTarget.ESNext,
      moduleResolution: ts.ModuleResolutionKind.Bundler,
    })
    const checker = program.getTypeChecker()
    const index = program.getSourceFile('src/services/api/index.ts')!
    const exports = checker.getExportsOfModule(checker.getSymbolAtLocation(index)!)
    for (const [route, keys] of Object.entries(routes)) {
      const pattern = new RegExp('^' + route.replace(/\{\w+\}/g, '[^/]+') + '$')
      const names = CALLS.filter(([, , method, path]) => pattern.test(`${method} ${path}`))
      expect(names, route).not.toHaveLength(0)
      for (const [label] of names) {
        const name = label.split(',')[0]!
        const fn = exports.find(symbol => symbol.name === name)!
        const signature = checker.getTypeOfSymbolAtLocation(fn, index).getCallSignatures()[0]!
        const result = checker.getAwaitedType(signature.getReturnType())!
        if (keys.length === 0) {
          expect(result.flags & (ts.TypeFlags.Void | ts.TypeFlags.Unknown), name).toBeTruthy()
        } else {
          expect(
            result
              .getProperties()
              .map(field => field.name)
              .sort(),
            name
          ).toEqual(keys)
        }
      }
    }
  })

  it.each(CALLS)('%s', async (_name, call, method, path, params, body) => {
    await call()

    expect(lastCall()).toEqual({ method, path, params, body })
  })

  it('names every call the module exports', () => {
    const named = new Set(CALLS.map(([name]) => name.split(',')[0]))
    const calls = Object.entries(api)
      .filter(([, value]) => typeof value === 'function')
      .map(([name]) => name)
      // Downloads and exports are tested separately. The remaining helpers make no requests.
      .filter(
        name =>
          ![
            'downloadBackup',
            'downloadVolumeBackup',
            'exportProject',
            'exportApplication',
            'refuses',
            'refusal',
            'backsUpLive',
            'backupBusyReason',
            'restoreRule',
            'settledState',
            'shortSha',
            'isBuildActive',
            'isWorkerWorkable',
            'isWorkerAddressable',
            'buildCommitLabel',
            'buildHeading',
          ].includes(name)
      )
      .filter(name => !name.startsWith('matches'))
    expect(calls.filter(name => !named.has(name))).toEqual([])
  })
})

describe('a build heading', () => {
  it.each([
    [{ ref: 'main', sha: 'a1b2c3d4e5', status: 'succeeded' as const }, 'main · a1b2c3d'],
    [{ ref: '', sha: null, status: 'running' as const }, 'Default branch'],
    [{ ref: null, sha: null, status: 'queued' as const }, 'Queued build'],
    [{ ref: null, sha: null, status: 'failed' as const }, 't1'],
  ])('of %j is %s', (fields, heading) => {
    expect(api.buildHeading({ task_id: 't1', ...fields })).toBe(heading)
  })
})

describe('downloading a backup', () => {
  function clicks() {
    const clicked: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      clicked.push(this.href)
    })
    return clicked
  }

  it.each([
    ['a platform backup', () => api.downloadBackup('b7'), '/api/backups/b7/download'],
    [
      'a volume backup',
      () => api.downloadVolumeBackup('demo', 'web', 'data', 'b7'),
      `${APP}/volumes/data/backups/b7/download`,
    ],
  ])('asks for the link of %s and then opens it', async (_name, call, path) => {
    const clicked = clicks()
    fetchMock.mockResolvedValue(reply({ url: 'https://s3.example.test/b.enc' }))

    await call()

    expect([lastCall().method, lastCall().path]).toEqual(['GET', path])
    expect(clicked).toEqual(['https://s3.example.test/b.enc'])
  })

  it('opens nothing when the link cannot be made', async () => {
    const clicked = clicks()
    fetchMock.mockResolvedValue(reply({ detail: 'S3 is not configured.' }, 400))

    await expect(api.downloadBackup('b3')).rejects.toThrow('S3 is not configured.')
    expect(clicked).toEqual([])
  })
})

describe('exports', () => {
  function saved() {
    const files: string[] = []
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:manager.test/1')
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      files.push(this.download)
    })
    return files
  }

  function names() {
    const [url] = fetchMock.mock.lastCall as [string]
    return new URL(url, 'http://manager.test').searchParams.getAll('applications')
  }

  it("asks for a project's export with the applications named and saves it under its name", async () => {
    const files = saved()

    await api.exportProject('demo', ['web', 'api'])

    expect([lastCall().method, lastCall().path, names()]).toEqual([
      'GET',
      '/api/projects/demo/export',
      ['web', 'api'],
    ])
    expect(files).toEqual(['demo.json'])
  })

  it("asks for an application's export and saves it under its project's and its name", async () => {
    const files = saved()

    await api.exportApplication('demo', 'web')

    expect([lastCall().method, lastCall().path]).toEqual(['GET', `${APP}/export`])
    expect(files).toEqual(['demo-web.json'])
  })

  it('saves nothing when the export fails', async () => {
    const files = saved()
    fetchMock.mockResolvedValue(reply({ detail: 'Application not found.' }, 404))

    await expect(api.exportProject('demo', ['gone'])).rejects.toThrow('Application not found.')
    expect(files).toEqual([])
  })
})

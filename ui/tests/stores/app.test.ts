import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  fetchAppInfo,
  fetchWorkers,
  pauseSage,
  resumeSage,
  type AppInfo,
  type SettingSection,
  type SettingsStatus,
  type SettingState,
  type WorkerListItem,
  type WorkerStatus,
} from '@/services/api'
import { watchState } from '@/lib/updates'
import { useAppStore } from '@/stores/app'
import { worker } from '../helpers/workers'

vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchAppInfo: vi.fn(),
  fetchWorkers: vi.fn(),
  pauseSage: vi.fn(),
  resumeSage: vi.fn(),
}))
vi.mock('@/lib/updates', () => ({ watchState: vi.fn() }))

const fetchInfo = vi.mocked(fetchAppInfo)
const fetchWorkerList = vi.mocked(fetchWorkers)
const watch = vi.mocked(watchState)

const last = <T>(items: T[]) => items[items.length - 1]!

// The topic as it is when the first state arrives at once. `onData()` is what the store gave to be called with each
// state of the info, the last topic it follows.
function onData() {
  return last(watch.mock.calls)![2] as unknown as (info: AppInfo) => void
}

// What the store gave to be called with each state of the workers.
function onWorkers() {
  return watch.mock.calls.find(call => call[0] === 'workers')![2] as unknown as (
    workers: WorkerListItem[]
  ) => void
}

function settings(state: SettingState = 'ok'): SettingsStatus {
  const section = {
    state,
    message: null,
    task_id: null,
    checked_at: null,
    details: null,
    testing: false,
  }
  return {
    tailscale: { ...section, channels: null },
    cloudflare: { ...section, channels: null },
    s3: { ...section, channels: null },
    notifications: { ...section, channels: null },
  }
}

function appInfo(overrides: Partial<AppInfo> = {}): AppInfo {
  return {
    version: '1.0.0',
    latest_version: null,
    domain: 'example.test',
    name: 'manager',
    ip: '100.64.0.1',
    start_time: '2026-10-24T10:00:00Z',
    state: 'running',
    restoring_from: null,
    migration: null,
    settings: settings(),
    ...overrides,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.spyOn(console, 'error').mockImplementation(() => {})
  fetchWorkerList.mockResolvedValue([])
  watch.mockImplementation(((
    topic: string,
    load: () => Promise<unknown>,
    receive: (data: unknown) => void
  ) => ({
    stop: vi.fn(),
    first: load().then(receive),
    refresh: vi.fn(async () => {
      try {
        receive(await load())
      } catch (err) {
        console.error(`Failed to load '${topic}' again:`, err)
      }
    }),
  })) as unknown as typeof watchState)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('the workers', () => {
  it('are followed from their route, and loading them does not hold the app back', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    fetchWorkerList.mockReturnValue(new Promise(() => {}))
    const store = useAppStore()

    await store.init()

    expect(watch).toHaveBeenCalledWith('workers', fetchWorkers, expect.any(Function))
    expect(store.workers).toBeNull()
  })

  it('are the list the manager sent, and each push replaces it', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    fetchWorkerList.mockResolvedValue([worker('w1')])
    const store = useAppStore()
    await store.init()
    await flushPromises()
    expect(store.workers).toEqual([worker('w1')])

    onWorkers()([worker('w1', 'offline'), worker('w2')])

    expect(store.workers?.map(entry => entry.hostname)).toEqual(['w1', 'w2'])
  })

  it('say why the first load failed, until a state arrives', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    fetchWorkerList.mockRejectedValue(new Error('Failed to fetch workers'))
    const store = useAppStore()

    await store.init()
    await flushPromises()
    expect(store.workersError).toBe('Failed to fetch workers')
    expect(store.workers).toBeNull()

    onWorkers()([worker('w1')])

    expect(store.workersError).toBe('')
    expect(store.workers).toEqual([worker('w1')])
  })

  it('give the status of each worker, and none for a name that is not listed or before the list has loaded', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    fetchWorkerList.mockResolvedValue([worker('w1', 'rebooting'), worker('w2')])
    const store = useAppStore()
    expect(store.workerStatus('w1')).toBeUndefined()

    await store.init()
    await flushPromises()

    expect(store.workerStatus('w1')).toBe('rebooting')
    expect(store.workerStatus('w2')).toBe('online')
    expect(store.workerStatus('w9')).toBeUndefined()
  })
})

describe('workersIndicator', () => {
  it('shows nothing until the workers have loaded', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    fetchWorkerList.mockReturnValue(new Promise(() => {}))
    const store = useAppStore()
    expect(store.workersIndicator).toBeUndefined()

    await store.init()

    expect(store.workersIndicator).toBeUndefined()
  })

  it.each([
    [[], { state: 'idle', label: 'No workers' }],
    [['online', 'online', 'online'], { state: 'ok', label: '3 of 3 online' }],
    [['online', 'online', 'offline'], { state: 'error', label: '2 of 3 online' }],
    [['offline', 'offline'], { state: 'error', label: '0 of 2 online' }],
    [['online', 'rebooting', 'not ready'], { state: 'error', label: '1 of 3 online' }],
  ] as [WorkerStatus[], unknown][])('shows %j as %j', async (statuses, indicator) => {
    fetchInfo.mockResolvedValue(appInfo())
    fetchWorkerList.mockResolvedValue(statuses.map((status, index) => worker(`w${index}`, status)))
    const store = useAppStore()

    await store.init()
    await flushPromises()

    expect(store.workersIndicator).toEqual(indicator)
  })

  it('follows the list when the manager pushes another', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    fetchWorkerList.mockResolvedValue([worker('w1')])
    const store = useAppStore()
    await store.init()
    await flushPromises()

    onWorkers()([worker('w1'), worker('w2', 'offline')])

    expect(store.workersIndicator).toEqual({ state: 'error', label: '1 of 2 online' })
  })
})

describe('sectionIndicator', () => {
  it.each([
    ['not_configured', { state: 'idle', label: 'Not configured' }],
    ['applying', { state: 'busy', label: 'Applying' }],
    ['ok', { state: 'ok', label: 'OK' }],
    ['retrying', { state: 'warning', label: 'Retrying' }],
    ['error', { state: 'error', label: 'Error' }],
  ] as const)('shows the state %s', async (state, indicator) => {
    fetchInfo.mockResolvedValue(appInfo({ settings: settings(state) }))
    const store = useAppStore()

    await store.init()

    expect(store.sectionIndicator('s3')).toEqual(indicator)
  })

  it('shows nothing before the info arrives or without settings', async () => {
    const store = useAppStore()
    expect(store.sectionIndicator('s3')).toBeUndefined()

    fetchInfo.mockResolvedValue(appInfo({ settings: null }))
    await store.init()
    expect(store.sectionIndicator('s3')).toBeUndefined()
  })

  it('reads the section it is asked for', async () => {
    const mixed = settings('ok')
    mixed.cloudflare.state = 'error'
    fetchInfo.mockResolvedValue(appInfo({ settings: mixed }))
    const store = useAppStore()

    await store.init()

    const sections: SettingSection[] = ['tailscale', 'cloudflare', 's3', 'notifications']
    expect(sections.map(section => store.sectionIndicator(section)?.label)).toEqual([
      'OK',
      'Error',
      'OK',
      'OK',
    ])
  })
})

describe('init and the info topic', () => {
  it('follows the info topic and has the info when it returns', async () => {
    fetchInfo.mockResolvedValue(appInfo({ version: '2.0.0' }))
    const store = useAppStore()

    await store.init()

    expect(watch).toHaveBeenCalledWith('info', fetchAppInfo, expect.anything())
    expect(store.info?.version).toBe('2.0.0')
  })

  it('lets the failure of the first load reach the caller', async () => {
    fetchInfo.mockRejectedValue(new Error('Failed to fetch app info'))

    await expect(useAppStore().init()).rejects.toThrow('Failed to fetch app info')
  })

  it('follows each topic once however often init is called', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    const store = useAppStore()

    await store.init()
    await store.init()

    expect(watch.mock.calls.map(call => call[0])).toEqual(['workers', 'info'])
  })

  it('takes each state the manager pushes', async () => {
    fetchInfo.mockResolvedValue(appInfo({ version: '1.0.0' }))
    const store = useAppStore()
    await store.init()

    onData()(appInfo({ version: '1.1.0', state: 'paused' }))

    expect(store.info?.version).toBe('1.1.0')
    expect(store.info?.state).toBe('paused')
  })

  it('keeps the last settings when the manager could not build them', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    const store = useAppStore()
    await store.init()

    onData()(appInfo({ settings: null, version: '1.1.0' }))

    expect(store.info?.version).toBe('1.1.0')
    expect(store.info?.settings).toEqual(settings())
  })
})

describe('refresh', () => {
  it('loads the info once more', async () => {
    fetchInfo.mockResolvedValueOnce(appInfo({ version: '1.0.0' }))
    const store = useAppStore()
    await store.init()

    fetchInfo.mockResolvedValueOnce(appInfo({ version: '1.2.0' }))
    await store.refresh()

    expect(store.info?.version).toBe('1.2.0')
  })

  it('keeps the last info when the manager does not answer', async () => {
    fetchInfo.mockResolvedValueOnce(appInfo({ version: '1.0.0' }))
    const store = useAppStore()
    await store.init()

    fetchInfo.mockRejectedValueOnce(new Error('down'))
    await store.refresh()

    expect(console.error).toHaveBeenCalledWith("Failed to load 'info' again:", expect.any(Error))
    expect(store.info?.version).toBe('1.0.0')
  })

  it('keeps the last settings when the manager could not build them', async () => {
    fetchInfo.mockResolvedValueOnce(appInfo())
    const store = useAppStore()
    await store.init()

    fetchInfo.mockResolvedValueOnce(appInfo({ settings: null }))
    await store.refresh()

    expect(store.info?.settings).toEqual(settings())
  })
})

describe('whether an update is available', () => {
  it.each([
    ['1.0.0', '1.2.3', true],
    ['1.2.3', '1.2.3', false],
    ['1.0.0', null, false],
  ] as const)('on %s with %s as the latest is %s', async (version, latest, expected) => {
    fetchInfo.mockResolvedValue(appInfo({ version, latest_version: latest }))
    const store = useAppStore()
    await store.init()

    expect(store.updateAvailable).toBe(expected)
  })
})

describe('whether S3 is configured', () => {
  it('is not before the info arrives or without settings', async () => {
    const store = useAppStore()
    expect(store.s3Configured).toBe(false)

    fetchInfo.mockResolvedValue(appInfo({ settings: null }))
    await store.init()
    expect(store.s3Configured).toBe(false)
  })

  it.each([
    ['not_configured', false],
    ['applying', true],
    ['ok', true],
    ['retrying', true],
    ['error', true],
  ] as const)('with S3 %s is %s', async (state, expected) => {
    fetchInfo.mockResolvedValue(appInfo({ settings: settings(state) }))
    const store = useAppStore()
    await store.init()

    expect(store.s3Configured).toBe(expected)
  })
})

describe('pausing and resuming', () => {
  it('shows the new state as soon as the manager answers and reconciles via refresh', async () => {
    fetchInfo
      .mockResolvedValueOnce(appInfo())
      .mockResolvedValueOnce(appInfo({ state: 'paused' }))
      .mockResolvedValueOnce(appInfo({ state: 'running' }))
    vi.mocked(pauseSage).mockResolvedValue({ state: 'paused' })
    vi.mocked(resumeSage).mockResolvedValue({ state: 'running' })
    const store = useAppStore()
    await store.init()

    await store.pause()
    expect(store.info?.state).toBe('paused')
    await store.resume()
    expect(store.info?.state).toBe('running')
  })

  it('keeps a newer pushed state when pause or resume resolves late', async () => {
    fetchInfo.mockResolvedValueOnce(appInfo({ state: 'running' }))
    let resolvePause!: (value: { state: 'paused' }) => void
    vi.mocked(pauseSage).mockReturnValue(
      new Promise<{ state: 'paused' }>(resolve => {
        resolvePause = resolve
      })
    )
    let resolveRefresh!: (value: AppInfo) => void
    fetchInfo.mockReturnValueOnce(
      new Promise<AppInfo>(resolve => {
        resolveRefresh = resolve
      })
    )
    const store = useAppStore()
    await store.init()

    const pausing = store.pause()
    // Another tab already resumed (or manager transitioned to stopping) before pause() answered.
    onData()(appInfo({ state: 'stopping' }))
    resolvePause({ state: 'paused' })
    await Promise.resolve()
    // Late pause reply must not regress the pushed state while refresh is pending.
    expect(store.info?.state).toBe('stopping')

    resolveRefresh(appInfo({ state: 'stopping' }))
    await pausing
    expect(store.info?.state).toBe('stopping')

    // Same for resume when a newer paused push arrived before resume() answered.
    let resolveResume!: (value: { state: 'running' }) => void
    vi.mocked(resumeSage).mockReturnValue(
      new Promise<{ state: 'running' }>(resolve => {
        resolveResume = resolve
      })
    )
    fetchInfo.mockResolvedValueOnce(appInfo({ state: 'paused' }))

    const resuming = store.resume()
    onData()(appInfo({ state: 'paused' }))
    resolveResume({ state: 'running' })
    await resuming
    expect(store.info?.state).toBe('paused')
  })

  it('keeps the state and passes the refusal on when the manager refuses', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    vi.mocked(pauseSage).mockRejectedValue(new Error('A restore is in progress'))
    const store = useAppStore()
    await store.init()

    await expect(store.pause()).rejects.toThrow('A restore is in progress')
    expect(store.info?.state).toBe('running')
  })
})

describe('the changes an action makes at once', () => {
  it('setState changes the state of the info, and does nothing before the info is there', async () => {
    const store = useAppStore()
    store.setState('paused')
    expect(store.info).toBeNull()

    fetchInfo.mockResolvedValue(appInfo())
    await store.init()
    store.setState('paused')
    expect(store.info?.state).toBe('paused')
  })

  it('setSettingApplying marks only that section', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    const store = useAppStore()
    await store.init()

    store.setSettingApplying('s3')

    expect(store.sectionIndicator('s3')).toEqual({ state: 'busy', label: 'Applying' })
    expect(store.sectionIndicator('cloudflare')).toEqual({ state: 'ok', label: 'OK' })
  })

  it('setSettingTesting marks only that section, apart from its state', async () => {
    fetchInfo.mockResolvedValue(appInfo())
    const store = useAppStore()
    await store.init()

    store.setSettingTesting('s3')

    expect(store.info?.settings?.s3.testing).toBe(true)
    expect(store.info?.settings?.cloudflare.testing).toBeFalsy()
    expect(store.sectionIndicator('s3')).toEqual({ state: 'ok', label: 'OK' })
  })

  it('setSettingApplying does nothing without the info', () => {
    const store = useAppStore()
    store.setSettingApplying('s3')
    expect(store.info).toBeNull()
  })

  it('changesRefusal explains non-running states and clears when running', async () => {
    const store = useAppStore()
    expect(store.changesRefusal).toBeUndefined()

    fetchInfo.mockResolvedValue(appInfo({ state: 'running' }))
    await store.init()
    expect(store.changesRefusal).toBeUndefined()

    store.setState('paused')
    expect(store.changesRefusal).toBe('Sage is paused.')

    store.setState('stopping')
    expect(store.changesRefusal).toBe('Sage is stopping.')

    store.setState('restoring')
    expect(store.changesRefusal).toBe('Sage is restoring a backup.')

    store.setState('running')
    expect(store.changesRefusal).toBeUndefined()
  })
})

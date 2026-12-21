import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import {
  fetchAppInfo,
  fetchWorkers,
  pauseSage,
  resumeSage,
  type AppInfo,
  type Indicator,
  type SettingSection,
  type WorkerCertificate,
  type WorkerListItem,
  type WorkerStatus,
} from '@/services/api'
import { settingIndicator } from '@/lib/indicators'
import { watchState, type WatchHandle } from '@/lib/updates'

const NON_RUNNING_REFUSALS: Record<Exclude<AppInfo['state'], 'running'>, string> = {
  paused: 'Sage is paused.',
  restoring: 'Sage is restoring a backup.',
  stopping: 'Sage is stopping.',
}

// The manager's status, which the sidebar, the banner, the restore overlay and the
// settings pages read, and the workers, which the sidebar and the pages of workers and
// applications read. The store follows the manager's `info` and `workers` topics.
export const useAppStore = defineStore('app', () => {
  const info = ref<AppInfo | null>(null)
  // Null until the first load; the error is the first load failing, until a state arrives.
  const workers = ref<WorkerListItem[] | null>(null)
  const workersError = ref('')

  const workersIndicator = computed<Indicator | undefined>(() => {
    if (!workers.value) return undefined
    const total = workers.value.length
    const online = workers.value.filter(worker => worker.view.status === 'online').length
    if (total === 0) return { state: 'idle', label: 'No workers' }
    return { state: online === total ? 'ok' : 'error', label: `${online} of ${total} online` }
  })

  const updateAvailable = computed(() => {
    const latest = info.value?.latest_version
    return !!(latest && latest !== info.value?.version)
  })

  // Whether S3 holds a complete config, as the manager's backup actions need it; false before the info has loaded.
  const s3Configured = computed(() => {
    const state = info.value?.settings?.s3?.state
    return state !== undefined && state !== 'not_configured'
  })

  // Why the manager refuses mutations now (app/api.py); undefined while running or before info loads.
  const changesRefusal = computed<string | undefined>(() => {
    const state = info.value?.state
    return state && state !== 'running' ? NON_RUNNING_REFUSALS[state] : undefined
  })

  // The status of the worker in the list, undefined before the list has loaded or for a name that is not in it.
  function workerStatus(hostname: string): WorkerStatus | undefined {
    return workers.value?.find(worker => worker.hostname === hostname)?.view.status
  }

  // The worker's own certificate in the list, as `workerStatus`.
  function workerCertificate(hostname: string): WorkerCertificate | undefined {
    return workers.value?.find(worker => worker.hostname === hostname)?.certificates.worker
  }

  function sectionIndicator(section: SettingSection): Indicator | undefined {
    const state = info.value?.settings?.[section]?.state
    return state ? settingIndicator(state) : undefined
  }

  let started: Promise<void> | null = null
  let infoWatch: WatchHandle | undefined
  const infoVersion = ref(0)

  // A part the manager couldn't build comes as null; the last value stays.
  function apply(next: AppInfo) {
    infoVersion.value++
    info.value = { ...next, settings: next.settings ?? info.value?.settings ?? null }
  }

  function showWorkers(next: WorkerListItem[]) {
    workers.value = next
    workersError.value = ''
  }

  async function refresh() {
    if (infoWatch) {
      await infoWatch.refresh()
      return
    }
    try {
      apply(await fetchAppInfo())
    } catch (err) {
      console.error('Failed to refresh the app info:', err)
    }
  }

  // The first info, which the app waits for, and the workers, which it does not; then the manager pushes each change.
  function init() {
    if (!started) {
      watchState('workers', fetchWorkers, showWorkers).first.catch(err => {
        workersError.value = err instanceof Error ? err.message : 'Failed to load workers'
      })
      infoWatch = watchState('info', fetchAppInfo, apply)
      started = infoWatch.first
    }
    return started
  }

  // Immediate updates after an action; when `ifVersion` is passed, skip if a newer `info` already arrived.
  function setState(state: AppInfo['state'], ifVersion?: number) {
    if (ifVersion !== undefined && infoVersion.value !== ifVersion) return
    if (info.value) info.value.state = state
  }

  // Pause and resume update the state at once if no newer push arrived, then reconcile via ordered refresh.
  async function pause() {
    const before = infoVersion.value
    await pauseSage()
    setState('paused', before)
    await refresh()
  }

  async function resume() {
    const before = infoVersion.value
    await resumeSage()
    setState('running', before)
    await refresh()
  }

  function setSettingApplying(section: SettingSection, ifVersion?: number) {
    if (ifVersion !== undefined && infoVersion.value !== ifVersion) return
    const entry = info.value?.settings?.[section]
    if (entry) entry.state = 'applying'
  }

  function setSettingTesting(section: SettingSection, ifVersion?: number) {
    if (ifVersion !== undefined && infoVersion.value !== ifVersion) return
    const entry = info.value?.settings?.[section]
    if (entry) entry.testing = true
  }

  return {
    // State
    info,
    infoVersion,
    workers,
    workersError,
    // Getters
    workersIndicator,
    updateAvailable,
    s3Configured,
    changesRefusal,
    workerStatus,
    workerCertificate,
    sectionIndicator,
    // Actions
    init,
    refresh,
    setState,
    pause,
    resume,
    setSettingApplying,
    setSettingTesting,
  }
})

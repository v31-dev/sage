import { formatDate, plural } from '@/lib/utils'
import {
  OPERATION_LABELS,
  WORKER_EVENT_LABELS,
  type ContainerEvent,
  type WorkerEvent,
} from '@/services/api'

export type ResourceEvent = ContainerEvent | WorkerEvent

export interface EventDetail {
  label: string
  value: string
}

// Each operation whose task holds its lines is listed once by its newest event; events without a task stay individually.
export function dedupeEventRuns<T extends ResourceEvent>(events: readonly T[]): T[] {
  const seen = new Set<string>()
  return events.filter(event => {
    if (!event.task_id) return true
    if (seen.has(event.task_id)) return false
    seen.add(event.task_id)
    return true
  })
}

export const eventRunKey = (event: ResourceEvent): string => event.task_id ?? `event-${event.id}`

export function formatContainerEventSummary(event: ContainerEvent): string {
  if (event.action === 'stop' && event.reason?.acknowledged_restore) {
    return 'Incomplete restore acknowledged'
  }
  if (event.action === 'health') {
    const {
      health,
      failing_streak: streak,
      cause,
    } = (event.reason ?? {}) as {
      health?: string
      failing_streak?: number | null
      cause?: string
    }
    if (health === 'exited') return `Ended by itself: ${cause}`
    if (health === 'running') return 'Found running'
    if (health !== 'unhealthy') return 'Health: healthy again'
    const failed = !streak
      ? ''
      : streak === 1
        ? ', failed once'
        : `, failed ${streak} times in a row`
    return `Health: unhealthy${failed}`
  }
  const action = OPERATION_LABELS[event.action as keyof typeof OPERATION_LABELS] ?? event.action
  const version = event.reason?.version
  return [
    `${action} ${event.transition}`,
    ...(typeof version === 'string' ? [version] : []),
    ...(event.reason?.emergency_mode === true ? ['Emergency mode'] : []),
  ].join(' · ')
}

export function formatContainerEventOption(event: ContainerEvent): string {
  return `${formatDate(event.created_at)} · ${formatContainerEventSummary(event)}`
}

export function formatWorkerEventSummary(event: WorkerEvent): string {
  const action = WORKER_EVENT_LABELS[event.action] ?? event.action
  if (event.transition === 'observed' && event.reason) {
    const status = typeof event.reason.status === 'string' ? event.reason.status : ''
    const detail = typeof event.reason.reason === 'string' ? event.reason.reason : ''
    if (status) return detail ? `${action}: ${status} (${detail})` : `${action}: ${status}`
    const from = typeof event.reason.from === 'string' ? event.reason.from : ''
    const to = typeof event.reason.to === 'string' ? event.reason.to : ''
    if (from && to) return `${action}: ${from} → ${to}`
    if (to) return `${action}: ${to}`
  }
  return `${action} ${event.transition}`
}

export function formatWorkerEventOption(event: WorkerEvent): string {
  return `${formatDate(event.created_at)} · ${formatWorkerEventSummary(event)}`
}

const DETAIL_LABELS: Record<string, string> = {
  deleted: 'Deleted',
  kept: 'Kept',
  reclaimed: 'Reclaimed',
  certificates: 'Certificates',
  started: 'Started',
  failed: 'Failed',
  error: 'Error',
  refusal: 'Refusal',
  detail: 'Detail',
  phase: 'Phase',
  outcome: 'Outcome',
  worker: 'Worker',
  boot_id: 'Boot ID',
  ssh: 'SSH',
  setup: 'Setup',
  owner: 'Owner',
}

function humanizeKey(key: string): string {
  if (DETAIL_LABELS[key]) return DETAIL_LABELS[key]
  return key
    .split('_')
    .map(part => (part ? part[0]!.toUpperCase() + part.slice(1) : ''))
    .join(' ')
}

export function formatEventDetails(
  event: ResourceEvent,
  omitKeys: readonly string[] = []
): EventDetail[] {
  if (!event.reason) return []
  const details: EventDetail[] = []
  for (const [key, raw] of Object.entries(event.reason)) {
    if (omitKeys.includes(key) || raw === null || raw === undefined || raw === '') continue
    if (Array.isArray(raw)) {
      if (raw.length === 0) continue
      details.push({ label: humanizeKey(key), value: raw.map(String).join(', ') })
      continue
    }
    if (key === 'force' && typeof raw === 'boolean') {
      if (raw) details.push({ label: 'Mode', value: 'Forced resync' })
      continue
    }
    if (key === 'cleaned' && typeof raw === 'boolean') {
      details.push({
        label: 'Cleanup',
        value: raw ? 'Worker cleaned' : 'Removed from Sage only',
      })
      continue
    }
    if (
      event.action === 'registry_cleanup' &&
      (key === 'deleted' || key === 'kept') &&
      typeof raw === 'number'
    ) {
      details.push({ label: humanizeKey(key), value: plural(raw, 'image') })
      continue
    }
    details.push({
      label: humanizeKey(key),
      value:
        typeof raw === 'string' ? raw : typeof raw === 'number' ? String(raw) : JSON.stringify(raw),
    })
  }
  return details
}

// An event's summary already names these keys, so its details leave them out.
export function containerEventDetails(event: ContainerEvent): EventDetail[] {
  return formatEventDetails(
    event,
    event.action === 'health' ? ['health', 'failing_streak'] : ['version', 'ref', 'emergency_mode']
  )
}

export function workerEventDetails(event: WorkerEvent): EventDetail[] {
  return formatEventDetails(
    event,
    event.transition === 'observed' ? ['status', 'reason', 'from', 'to'] : []
  )
}

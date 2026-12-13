import { describe, expect, it } from 'vitest'
import {
  dedupeEventRuns,
  eventRunKey,
  formatContainerEventSummary,
  formatEventReason,
  formatWorkerEventSummary,
} from '@/lib/events'
import type { ContainerEvent, WorkerEvent } from '@/services/api'

const containerEvent = (overrides: Partial<ContainerEvent> = {}): ContainerEvent => ({
  id: 1,
  action: 'deploy',
  transition: 'succeeded',
  operation_id: 'o1',
  reason: null,
  task_id: 't1',
  created_at: '2026-01-01T12:00:00',
  ...overrides,
})

const workerEvent = (overrides: Partial<WorkerEvent> = {}): WorkerEvent => ({
  id: 1,
  action: 'infrastructure',
  transition: 'succeeded',
  operation_id: null,
  reason: null,
  task_id: 't1',
  created_at: '2026-01-01T12:00:00',
  ...overrides,
})

describe('event helpers', () => {
  it('deduplicates events by task_id while keeping taskless events individually', () => {
    const runs = dedupeEventRuns([
      containerEvent({ id: 4, task_id: 't2', transition: 'succeeded' }),
      containerEvent({ id: 3, task_id: 't2', transition: 'admitted' }),
      containerEvent({ id: 2, task_id: null, action: 'health' }),
      containerEvent({ id: 1, task_id: null, action: 'health' }),
    ])

    expect(runs.map(eventRunKey)).toEqual(['t2', 'event-2', 'event-1'])
  })

  it('formats container health and operation summaries', () => {
    expect(
      formatContainerEventSummary(
        containerEvent({ action: 'health', transition: 'observed', reason: { health: 'healthy' } })
      )
    ).toBe('Health: healthy again')
    expect(
      formatContainerEventSummary(
        containerEvent({
          action: 'health',
          transition: 'observed',
          reason: { health: 'unhealthy', failing_streak: 3 },
        })
      )
    ).toBe('Health: unhealthy, failed 3 times in a row')
    expect(
      formatContainerEventSummary(containerEvent({ action: 'reboot_start', transition: 'failed' }))
    ).toBe('Start after reboot failed')
  })

  it('formats worker observed transitions and operation summaries', () => {
    expect(
      formatWorkerEventSummary(
        workerEvent({
          action: 'connectivity',
          transition: 'observed',
          reason: { status: 'offline', reason: 'ssh_unreachable' },
        })
      )
    ).toBe('Connectivity: offline (ssh_unreachable)')
    expect(
      formatWorkerEventSummary(
        workerEvent({
          action: 'readiness',
          transition: 'observed',
          reason: { status: 'online', reason: null },
        })
      )
    ).toBe('Readiness: online')
    expect(
      formatWorkerEventSummary(workerEvent({ action: 'repair', transition: 'succeeded' }))
    ).toBe('Stack repair succeeded')
  })

  it('formats structured reasons cleanly and skips empty values', () => {
    expect(formatEventReason(null)).toBe('')
    expect(formatEventReason({ error: 'timeout', streak: 2, empty: '', ignored: null })).toBe(
      'error: timeout · streak: 2'
    )
  })
})

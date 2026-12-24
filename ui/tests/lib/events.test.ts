import { describe, expect, it } from 'vitest'
import {
  containerEventDetails,
  dedupeEventRuns,
  eventRunKey,
  formatContainerEventSummary,
  formatEventDetails,
  formatWorkerEventSummary,
  workerEventDetails,
} from '@/lib/events'
import type { ContainerEvent, WorkerEvent } from '@/services/api'

const containerEvent = (overrides: Partial<ContainerEvent> = {}): ContainerEvent => ({
  id: 1,
  action: 'deploy',
  transition: 'succeeded',
  operation_id: 'o1',
  reason: null,
  task_id: 't1',
  task: null,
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
  task: null,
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
      formatContainerEventSummary(
        containerEvent({
          action: 'health',
          transition: 'observed',
          reason: { health: 'exited', cause: 'it exited with code 1' },
        })
      )
    ).toBe('Ended by itself: it exited with code 1')
    expect(
      formatContainerEventSummary(
        containerEvent({ action: 'health', transition: 'observed', reason: { health: 'running' } })
      )
    ).toBe('Found running')
    expect(
      formatContainerEventSummary(containerEvent({ action: 'reboot_start', transition: 'failed' }))
    ).toBe('Start after restart failed')
    expect(
      formatContainerEventSummary(
        containerEvent({
          action: 'stop',
          transition: 'verified',
          reason: { acknowledged_restore: 'r1' },
        })
      )
    ).toBe('Incomplete restore acknowledged')
  })

  it('names the version a deploy event records, and leaves it and the ref out of its details', () => {
    const reason = {
      image: '127.0.0.1:5000/1:a1b2c3d-b@sha256:3f2a9c1b7d4e',
      build: 'b1',
      ref: 'main',
      commit: 'a1b2c3d',
      version: 'main (a1b2c3d)',
    }
    const failed = containerEvent({ transition: 'failed', reason: { ...reason, error: 'boom' } })
    expect(formatContainerEventSummary(failed)).toBe('Deploy failed · main (a1b2c3d)')
    expect(containerEventDetails(failed).map(detail => detail.label)).toEqual([
      'Image',
      'Build',
      'Commit',
      'Error',
    ])
    expect(
      formatContainerEventSummary(containerEvent({ reason: { image: 'nginx@sha256:3f2a' } }))
    ).toBe('Deploy succeeded')
  })

  it('names Emergency mode after the version a deploy event records, and leaves it out of its details', () => {
    const event = containerEvent({
      reason: { image: 'nginx@sha256:3f2a', version: 'v1.2 (3f2a9c1b7d4e)', emergency_mode: true },
    })
    expect(formatContainerEventSummary(event)).toBe(
      'Deploy succeeded · v1.2 (3f2a9c1b7d4e) · Emergency mode'
    )
    expect(containerEventDetails(event).map(detail => detail.label)).toEqual(['Image'])
    expect(formatContainerEventSummary(containerEvent({ reason: { emergency_mode: true } }))).toBe(
      'Deploy succeeded · Emergency mode'
    )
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
    ).toBe('Services repair succeeded')
  })

  it('formats structured reasons into readable label/value pairs and skips empty/omitted entries', () => {
    expect(formatEventDetails(workerEvent({ reason: null }))).toEqual([])
    expect(
      formatEventDetails(
        workerEvent({
          action: 'registry_cleanup',
          reason: { deleted: 1, kept: 2, empty: '', ignored: null },
        })
      )
    ).toEqual([
      { label: 'Deleted', value: '1 image' },
      { label: 'Kept', value: '2 images' },
    ])
    expect(
      formatEventDetails(
        workerEvent({
          action: 'infrastructure',
          reason: { force: true, failed: [] },
        })
      )
    ).toEqual([{ label: 'Mode', value: 'Forced resync' }])
    expect(
      formatEventDetails(
        workerEvent({
          action: 'connectivity',
          transition: 'observed',
          reason: { status: 'online', reason: null },
        }),
        ['status', 'reason']
      )
    ).toEqual([])
  })

  it('leaves out of the details what the summary already says', () => {
    const health = containerEvent({
      action: 'health',
      transition: 'observed',
      reason: { health: 'unhealthy', failing_streak: 2, detail: 'timeout' },
    })
    expect(containerEventDetails(health)).toEqual([{ label: 'Detail', value: 'timeout' }])
    expect(
      containerEventDetails(containerEvent({ reason: { health: 'x', phase: 'pull' } }))
    ).toEqual([
      { label: 'Health', value: 'x' },
      { label: 'Phase', value: 'pull' },
    ])

    const observed = workerEvent({
      action: 'connectivity',
      transition: 'observed',
      reason: { status: 'online', reason: 'ok', from: 'a', to: 'b', detail: 'ping' },
    })
    expect(workerEventDetails(observed)).toEqual([{ label: 'Detail', value: 'ping' }])
    expect(workerEventDetails(workerEvent({ reason: { status: 'done' } }))).toEqual([
      { label: 'Status', value: 'done' },
    ])
  })
})

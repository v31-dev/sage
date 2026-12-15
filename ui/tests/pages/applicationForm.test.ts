import { describe, expect, it } from 'vitest'
import {
  applicationToForm,
  emptyApplicationForm,
  formToApplicationUpdate,
  HEALTH_DEFAULTS,
} from '@/pages/Application/applicationForm'
import type { Application } from '@/services/api'

function app(overrides: Partial<Application> = {}): Application {
  return {
    id: 1,
    name: 'web',
    label: 'Web',
    description: 'Frontend',
    type: 'docker',
    image: 'nginx:latest',
    repo: null,
    path: null,
    command: null,
    env: 'A=1',
    args: null,
    build_secrets: null,
    health_check: null,
    memory_limit_mb: null,
    cpu_limit: null,
    emergency_mode: false,
    project: { name: 'demo', label: 'Demo' },
    container_count: 0,
    active_count: 0,
    containers: [],
    volumes: [],
    response_headers: { defaults: {}, changes: {}, own_allowed: [] },
    latest_build: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  } as unknown as Application
}

describe('applicationForm', () => {
  it('converts memory limits in whole GB cleanly and round-trips to MB', () => {
    const form = applicationToForm(app({ memory_limit_mb: 2048, cpu_limit: 0.5 }))
    expect(form.memory).toBe(2)
    expect(form.memoryUnit).toBe('GB')
    expect(form.cpus).toBe(0.5)

    const payload = formToApplicationUpdate(form)
    expect(payload.memory_limit_mb).toBe(2048)
    expect(payload.cpu_limit).toBe(0.5)
  })

  it('keeps non-whole-GB memory limits in MB and nulls empty limits', () => {
    const mbForm = applicationToForm(app({ memory_limit_mb: 512 }))
    expect(mbForm.memory).toBe(512)
    expect(mbForm.memoryUnit).toBe('MB')
    expect(formToApplicationUpdate(mbForm).memory_limit_mb).toBe(512)

    const empty = emptyApplicationForm()
    expect(formToApplicationUpdate(empty).memory_limit_mb).toBeNull()
    expect(formToApplicationUpdate(empty).cpu_limit).toBeNull()
  })

  it('maps image, none, and custom health check modes accurately', () => {
    expect(applicationToForm(app({ health_check: null })).health).toBe('image')
    expect(
      formToApplicationUpdate(applicationToForm(app({ health_check: null }))).health_check
    ).toBeNull()

    const noneForm = applicationToForm(app({ health_check: { mode: 'none' } }))
    expect(noneForm.health).toBe('none')
    expect(formToApplicationUpdate(noneForm).health_check).toEqual({ mode: 'none' })

    const custom = {
      mode: 'custom' as const,
      command: 'curl -f localhost/health',
      interval: 15,
      timeout: 5,
      retries: 2,
      start_period: 10,
    }
    const customForm = applicationToForm(app({ health_check: custom }))
    expect(customForm.health).toBe('custom')
    expect(customForm.healthCheck).toMatchObject(custom)
    expect(formToApplicationUpdate(customForm).health_check).toMatchObject(custom)
    expect(applicationToForm(app()).healthCheck).toEqual(HEALTH_DEFAULTS)
  })
})

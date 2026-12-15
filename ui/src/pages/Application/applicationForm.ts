import type { Application, HealthCheck } from '@/services/api'

// Docker's own defaults, which a custom check starts from.
export const HEALTH_DEFAULTS = {
  command: '',
  interval: 30,
  timeout: 30,
  retries: 3,
  start_period: 0,
}

export const HEALTH_NUMBERS = [
  { key: 'interval', label: 'Interval (seconds)' },
  { key: 'timeout', label: 'Timeout (seconds)' },
  { key: 'retries', label: 'Retries' },
  { key: 'start_period', label: 'Start period (seconds)' },
] as const

export interface ApplicationFormState {
  label: string
  description: string
  type: string
  image: string
  repo: string
  path: string
  env: string
  args: string
  build_secrets: string
  command: string
  health: 'image' | HealthCheck['mode']
  healthCheck: {
    command: string
    interval: number
    timeout: number
    retries: number
    start_period: number
  }
  memory: number | ''
  memoryUnit: 'MB' | 'GB'
  cpus: number | ''
  emergency_mode: boolean
}

export function emptyApplicationForm(): ApplicationFormState {
  return {
    label: '',
    description: '',
    type: 'docker',
    image: '',
    repo: '',
    path: 'Dockerfile',
    env: '',
    args: '',
    build_secrets: '',
    command: '',
    health: 'image',
    healthCheck: { ...HEALTH_DEFAULTS },
    memory: '',
    memoryUnit: 'MB',
    cpus: '',
    emergency_mode: false,
  }
}

export function applicationToForm(application: Application): ApplicationFormState {
  const check = application.health_check
  const memory = application.memory_limit_mb
  const memoryUnit: 'MB' | 'GB' = memory && memory % 1024 === 0 ? 'GB' : 'MB'
  return {
    label: application.label || '',
    description: application.description || '',
    type: application.type || 'docker',
    image: application.image || '',
    repo: application.repo || '',
    path: application.path || 'Dockerfile',
    env: application.env || '',
    args: application.args || '',
    build_secrets: application.build_secrets || '',
    command: application.command || '',
    health: check?.mode ?? 'image',
    healthCheck: {
      ...HEALTH_DEFAULTS,
      ...(check?.mode === 'custom' ? check : {}),
    },
    memory: memory == null ? '' : memoryUnit === 'GB' ? memory / 1024 : memory,
    memoryUnit,
    cpus: application.cpu_limit ?? '',
    emergency_mode: application.emergency_mode,
  }
}

export function formToApplicationUpdate(form: ApplicationFormState) {
  return {
    label: form.label.trim() || null,
    description: form.description || null,
    type: form.type || null,
    image: form.image || null,
    repo: form.repo || null,
    path: form.path || null,
    command: form.command || null,
    env: form.env || null,
    args: form.args || null,
    build_secrets: form.build_secrets || null,
    health_check:
      form.health === 'image'
        ? null
        : form.health === 'none'
          ? ({ mode: 'none' } as const)
          : ({ mode: 'custom', ...form.healthCheck } as const),
    memory_limit_mb:
      form.memory === '' ? null : Math.round(form.memory * (form.memoryUnit === 'GB' ? 1024 : 1)),
    cpu_limit: form.cpus === '' ? null : form.cpus,
    emergency_mode: form.emergency_mode,
  }
}

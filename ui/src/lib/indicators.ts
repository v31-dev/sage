import type {
  ApplicationSummary,
  Backup,
  BackupState,
  BuildStatus,
  CertificateInfo,
  ContainerHeadline,
  ContainerView,
  DomainStatus,
  DomainView,
  Indicator,
  IndicatorState,
  InfraContainer,
  PlatformCopy,
  MigrationRun,
  SettingState,
  TunnelStatus,
  WorkerCertificate,
  WorkerStatus,
  WorkerView,
} from '@/services/api'

const SETTING_INDICATORS: Record<SettingState, Indicator> = {
  not_configured: { state: 'idle', label: 'Not configured' },
  applying: { state: 'busy', label: 'Applying' },
  ok: { state: 'ok', label: 'OK' },
  retrying: { state: 'warning', label: 'Retrying' },
  error: { state: 'error', label: 'Error' },
}

const WORKER_INDICATORS: Record<WorkerStatus, Indicator> = {
  online: { state: 'ok', label: 'online' },
  'not ready': { state: 'warning', label: 'not ready' },
  offline: { state: 'error', label: 'offline' },
  broken: { state: 'error', label: 'broken' },
  checking: { state: 'busy', label: 'checking' },
  adding: { state: 'busy', label: 'adding' },
  repairing: { state: 'busy', label: 'repairing' },
  rebooting: { state: 'busy', label: 'rebooting' },
  removing: { state: 'busy', label: 'removing' },
}

const CONTAINER_INDICATORS: Record<ContainerHeadline, Indicator> = {
  active: { state: 'ok', label: 'active' },
  emergency: { state: 'warning', label: 'emergency' },
  inactive: { state: 'idle', label: 'inactive' },
  deploying: { state: 'busy', label: 'deploying' },
  starting: { state: 'busy', label: 'starting' },
  stopping: { state: 'busy', label: 'stopping' },
  deleting: { state: 'busy', label: 'deleting' },
  backup: { state: 'busy', label: 'backup' },
  restoring: { state: 'busy', label: 'restoring' },
  recovering: { state: 'busy', label: 'recovering' },
  error: { state: 'error', label: 'error' },
  checking: { state: 'busy', label: 'checking' },
}

// A container's badge says what is wrong in a word or two, from the reason the manager gave.
const CONTAINER_REASON_LABELS: Record<string, string> = {
  failed: 'failed',
  unreachable: 'unreachable',
  unexpected_exit: 'exited',
  unexpected_running: 'running when stopped',
  unexpected_deployment: 'wrong deployment',
  restored: 'from before restore',
  restore_incomplete: 'restore incomplete',
  authority: 'another Sage',
  backup_interrupted: 'resuming',
  unhealthy: 'unhealthy',
}

// What each container reason means; `detail` when the manager's detail reads as part of it.
const CONTAINER_REASONS: Record<string, { text: string; detail?: boolean }> = {
  restored: { text: 'Its deployment is from before the platform was restored' },
  restore_incomplete: { text: 'A volume restore may be incomplete', detail: true },
  authority: { text: 'Another Sage manages it' },
  invalid_record: { text: "Its state on its worker can't be read, so it is being stopped" },
  backup_interrupted: {
    text: 'An automatic backup was cut off; it is being started again as it was',
  },
  interrupted: { text: 'Its last action was cut off, so it is being stopped' },
  failed: { text: 'It failed', detail: true },
  unreachable: { text: "Its worker can't be reached" },
  unexpected_running: { text: 'It is running though it was stopped' },
  unexpected_exit: { text: 'It stopped unexpectedly' },
  unexpected_deployment: { text: 'It is running a deployment it was not deployed with' },
  unhealthy: { text: 'Its health check is failing' },
}

// A worker's badge says what is wrong in a word or two, from the reason the manager gave.
const WORKER_REASON_LABELS: Record<string, string> = {
  unreachable: 'offline',
  ssh_unreachable: 'SSH down',
  tailnet_unreachable: 'tunnel only',
  owned_elsewhere: 'another Sage',
  other_worker: 'another worker',
  setup_failed: 'setup failed',
  not_reporting: 'no reports',
  stack_down: 'services down',
  traefik_down: 'Traefik down',
  traefik_unchecked: 'Traefik unchecked',
  manager_offline: 'manager offline',
  unobserved: 'checking',
}

// What each reason of a worker's state means; `detail` when the manager's detail reads as part of it.
const WORKER_REASONS: Record<string, { text: string; detail?: boolean }> = {
  renamed: { text: 'Its machine has another name in Tailscale now', detail: true },
  replaced: { text: 'Another machine has its name in Tailscale now' },
  unreachable: { text: "It can't be reached" },
  ssh_unreachable: { text: "Sage can't reach it to manage it" },
  tailnet_unreachable: { text: "Its public names work, but Sage can't reach it" },
  manager_offline: { text: 'The manager is not connected to the tailnet' },
  unobserved: { text: "It hasn't been checked yet" },
  owned_elsewhere: { text: 'Another Sage manages it' },
  other_worker: { text: 'Its machine is set up as another worker', detail: true },
  setup_failed: { text: 'Its setup failed' },
  not_reporting: { text: "It isn't sending its status" },
  stack_down: { text: 'Part of what runs your applications there is down', detail: true },
  traefik_down: { text: "It isn't serving its names" },
  traefik_unchecked: { text: "It hasn't been checked yet" },
}

// What each reason of a Domain's state means; `detail` when its error reads as part of it.
const DOMAIN_REASONS: Record<string, { text: string; detail?: boolean }> = {
  route: { text: 'It could not be set up on its worker', detail: true },
  dns: { text: 'Its DNS could not be updated', detail: true },
  drifted: { text: 'It is being brought back in line with its settings' },
  worker_not_ready: { text: 'Its worker is not ready' },
  not_applied: { text: 'Not set up yet' },
}

const DOMAIN_INDICATORS: Record<DomainStatus, Indicator> = {
  pending: { state: 'idle', label: 'pending' },
  syncing: { state: 'busy', label: 'syncing' },
  synced: { state: 'ok', label: 'synced' },
  error: { state: 'error', label: 'sync failed' },
}

const BUILD_INDICATORS: Record<BuildStatus | 'cancelling', Indicator> = {
  queued: { state: 'idle', label: 'Queued' },
  running: { state: 'busy', label: 'Building' },
  cancelling: { state: 'busy', label: 'Cancelling' },
  succeeded: { state: 'ok', label: 'Built' },
  failed: { state: 'error', label: 'Failed' },
  cancelled: { state: 'idle', label: 'Cancelled' },
  interrupted: { state: 'warning', label: 'Interrupted' },
}

export function settingIndicator(state: SettingState): Indicator {
  return SETTING_INDICATORS[state]
}

const BACKUP_INDICATORS: Record<BackupState, Indicator> = {
  corrupted: { state: 'error', label: 'Corrupted' },
  running: { state: 'busy', label: 'In progress' },
  succeeded: { state: 'ok', label: 'Completed' },
  failed: { state: 'error', label: 'Failed' },
  cancelled: { state: 'idle', label: 'Cancelled' },
  interrupted: { state: 'warning', label: 'Interrupted' },
}

// A backup's state, or what is being done to it: deleting it, or saving its note.
export function backupIndicator(backup: Backup): Indicator {
  if (backup.deleting) return { state: 'busy', label: 'Deleting' }
  if (backup.saving_note) return { state: 'busy', label: 'Saving note' }
  return BACKUP_INDICATORS[backup.status]
}

// A certificate Sage issues for its names: retiring once no name needs it, else whether it is ready.
export function issuedCertificateIndicator({ names, valid }: CertificateInfo): Indicator {
  if (!names.length) return { state: 'idle', label: 'retiring' }
  return valid ? { state: 'ok', label: 'ready' } : { state: 'warning', label: 'not ready' }
}

// Whether the worker's internal names have their certificate: issued for them, then synced to the worker.
export function certificateIndicator(certificate: WorkerCertificate): Indicator {
  if (certificate.error && (!certificate.covered || !certificate.synced)) {
    return { state: 'error', label: 'update failed' }
  }
  if (!certificate.covered) return { state: 'busy', label: 'waiting' }
  if (!certificate.synced) return { state: 'busy', label: 'syncing' }
  return { state: certificate.error ? 'warning' : 'ok', label: 'ready' }
}

export function platformCopyIndicator(copy: PlatformCopy | null): Indicator {
  if (!copy) return { state: 'idle', label: 'not checked yet' }
  return copy.error
    ? { state: 'warning', label: 'not up to date' }
    : { state: 'ok', label: 'up to date' }
}

export function tunnelIndicator(status: TunnelStatus): Indicator {
  const state: IndicatorState =
    status === 'healthy'
      ? 'ok'
      : status === 'degraded'
        ? 'warning'
        : status === 'down'
          ? 'error'
          : 'idle'
  return { state, label: `tunnel ${status}` }
}

// How many of its containers are active: an application has no state of its own.
export function applicationIndicator({
  active_count,
  container_count,
}: ApplicationSummary): Indicator {
  if (container_count === 0) return { state: 'idle', label: 'No containers' }
  return {
    state: active_count === container_count ? 'ok' : active_count === 0 ? 'idle' : 'warning',
    label: `${active_count} of ${container_count} active`,
  }
}

export function containerIndicator(headline: ContainerHeadline, reason?: string | null): Indicator {
  const label = reason ? CONTAINER_REASON_LABELS[reason] : undefined
  return label ? { ...CONTAINER_INDICATORS[headline], label } : CONTAINER_INDICATORS[headline]
}

// Why the container is in its state, for people; empty when the manager gave no reason.
export function containerReason({ reason, detail }: ContainerView): string {
  if (!reason) return ''
  const meaning = CONTAINER_REASONS[reason]
  if (!meaning) return reason
  return meaning.detail && detail ? `${meaning.text}: ${detail}` : `${meaning.text}.`
}

export function workerIndicator(status: WorkerStatus, reason?: string | null): Indicator {
  const label = reason ? WORKER_REASON_LABELS[reason] : undefined
  return label ? { ...WORKER_INDICATORS[status], label } : WORKER_INDICATORS[status]
}

// Why the worker is in its state, for people; empty when it is online or busy with a task of its own.
export function workerReason({ reason, detail }: WorkerView): string {
  if (!reason) return ''
  const meaning = WORKER_REASONS[reason]
  if (!meaning) return reason
  return meaning.detail && detail ? `${meaning.text}: ${detail}` : `${meaning.text}.`
}

export function pathIndicator(path: string): Indicator {
  return { state: path === 'direct' ? 'ok' : 'warning', label: path }
}

export function infraIndicator(container: InfraContainer): Indicator {
  const { name, status } = container
  const state: IndicatorState =
    status === 'running'
      ? 'ok'
      : status === 'restarting' || status === 'paused'
        ? 'warning'
        : 'error'
  return { state, label: `${name}: ${status}` }
}

const SEVERITY: Record<IndicatorState, number> = {
  ok: 0,
  busy: 1,
  idle: 1,
  warning: 2,
  error: 3,
}

export function stackServiceIndicator(
  container: InfraContainer,
  tunnel?: TunnelStatus | null
): Indicator {
  const base = infraIndicator(container)
  if (!tunnel) return { state: base.state, label: container.status }
  const tunnelState = tunnelIndicator(tunnel).state
  const state = SEVERITY[tunnelState] > SEVERITY[base.state] ? tunnelState : base.state
  return { state, label: `${container.status} · ${tunnel}` }
}

export function domainIndicator(status: DomainStatus): Indicator {
  return DOMAIN_INDICATORS[status]
}

// Why the Domain is in its state, for people; empty when it is synced or syncing.
export function domainReason({ reason, error }: DomainView): string {
  if (!reason) return ''
  const meaning = DOMAIN_REASONS[reason]
  if (!meaning) return reason
  return meaning.detail && error ? `${meaning.text}: ${error}` : `${meaning.text}.`
}

export function buildIndicator(status: BuildStatus | 'cancelling'): Indicator {
  return BUILD_INDICATORS[status]
}

export function taskIndicator(status: string): Indicator {
  const state: IndicatorState =
    status === 'completed'
      ? 'ok'
      : status === 'failed'
        ? 'error'
        : status === 'cancelled' || status === 'interrupted'
          ? 'warning'
          : status === 'running'
            ? 'busy'
            : 'idle'
  return { state, label: status }
}

const EVENT_INDICATORS: Record<string, Indicator> = {
  admitted: { state: 'busy', label: 'admitted' },
  succeeded: { state: 'ok', label: 'succeeded' },
  verified: { state: 'ok', label: 'verified' },
  recovered: { state: 'ok', label: 'recovered' },
  interrupted: { state: 'warning', label: 'interrupted' },
  rejected: { state: 'error', label: 'rejected' },
  failed: { state: 'error', label: 'failed' },
  recovery_failed: { state: 'error', label: 'recovery failed' },
}

// Observations carry their state in the event summary, so they have no outcome badge.
export function eventIndicator(transition: string): Indicator | undefined {
  return EVENT_INDICATORS[transition]
}

const MIGRATION_INDICATORS: Record<MigrationRun['outcome'], Indicator> = {
  applied: { state: 'ok', label: 'applied' },
  refused: { state: 'error', label: 'refused' },
  unfinished: { state: 'warning', label: 'not finished' },
}

export function migrationIndicator(outcome: MigrationRun['outcome']): Indicator {
  return MIGRATION_INDICATORS[outcome]
}

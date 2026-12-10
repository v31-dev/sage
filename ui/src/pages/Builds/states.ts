import type { BuildApplication, BuildStatus, IndicatorState } from '@/services/api'

// What each state of a build looks like; `cancelling` is a build whose Cancel was asked while it runs.
export const BUILD_STATES: Record<
  BuildStatus | 'cancelling',
  { state: IndicatorState; label: string }
> = {
  queued: { state: 'idle', label: 'Queued' },
  running: { state: 'busy', label: 'Building' },
  cancelling: { state: 'busy', label: 'Cancelling' },
  succeeded: { state: 'ok', label: 'Built' },
  failed: { state: 'error', label: 'Failed' },
  cancelled: { state: 'idle', label: 'Cancelled' },
  interrupted: { state: 'warning', label: 'Interrupted' },
}

export const applicationName = (application: BuildApplication | null) =>
  application ? `${application.project.label} / ${application.label}` : 'Deleted application'

export const applicationPath = (application: BuildApplication) =>
  `/applications/${application.project.name}/${application.name}`

export const shortSha = (sha: string) => sha.slice(0, 12)

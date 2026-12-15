import { request } from '@/lib/api'
import { applicationPath } from './_common'

// The application a build is of, as its Builds page names and links it.
export interface BuildApplication {
  id: number
  name: string
  label: string
  project: { name: string; label: string }
}

export type BuildStatus =
  'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'

// A build queued, running or finished. `ref`, `sha` and `commit_url` once it started (`ref` empty for the default
// branch), `digest` once it succeeded, `reason` once it failed, was cancelled or interrupted.
export interface Build {
  task_id: string
  status: BuildStatus
  worker: string
  ref: string | null
  sha: string | null
  commit_url: string | null
  digest: string | null
  reason: string | null
  queued_at: string | null
  started_at: string | null
  finished_at: string | null
  // The Deploys waiting on it, while it is queued or running.
  deploys: { task_id: string; worker: string }[]
  // The workers whose containers currently run this build.
  deployed_on: string[]
}

// The build a Git container's last deployment ran, with its ref and commit while its row is still kept.
export interface DeployedBuild {
  task_id: string
  ref: string | null
  sha: string | null
  commit_url: string | null
  finished_at: string | null
  exists: boolean
}

export const shortSha = (sha: string) => sha.slice(0, 7)

// Whether a build is still queued or running.
export const isBuildActive = (build: Pick<Build, 'status'> | null | undefined): boolean =>
  build?.status === 'queued' || build?.status === 'running'

// The ref and short commit of a build, e.g. "main · a1b2c3d" or "Default branch · a1b2c3d"; empty before it starts.
export function buildCommitLabel(build: { ref: string | null; sha: string | null }): string {
  if (build.ref === null) return ''
  const refName = build.ref || 'Default branch'
  return build.sha ? `${refName} · ${shortSha(build.sha)}` : refName
}

// What a build is headed by: its ref and commit, else "Queued build" before it starts, else its id.
export function buildHeading(build: Pick<Build, 'ref' | 'sha' | 'status' | 'task_id'>): string {
  return buildCommitLabel(build) || (build.status === 'queued' ? 'Queued build' : build.task_id)
}

export interface ApplicationBuildsResponse {
  application: BuildApplication
  // The builds running and queued, in their turn.
  active: Build[]
  // The builds that ended, newest first.
  finished: Build[]
}

export const fetchApplicationBuilds = (project: string, application: string) =>
  request<ApplicationBuildsResponse>('GET', `${applicationPath(project, application)}/builds`)

// `removed` when it was queued, `cancelling` while it runs: it ends once its work is stopped.
export const cancelBuild = (project: string, application: string, taskId: string) =>
  request<{ outcome: 'removed' | 'cancelling' }>(
    'POST',
    `${applicationPath(project, application)}/builds/${taskId}/cancel`
  )

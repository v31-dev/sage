import { request } from '@/lib/api'

// The application a build is of, as the page names and links it.
export interface BuildApplication {
  id: number
  name: string
  label: string
  project: { name: string; label: string }
}

export type BuildStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'interrupted'

// A build queued, running or finished. `ref` and `sha` once it started (`ref` empty for the default branch), `reason`
// once it failed, was cancelled or interrupted; `application` is null once the application is gone.
export interface Build {
  task_id: string
  status: BuildStatus
  application: BuildApplication | null
  worker: string
  ref: string | null
  sha: string | null
  reason: string | null
  queued_at: string | null
  started_at: string | null
  finished_at: string | null
  // The Deploys waiting on it, while it is queued or running.
  deploys: { task_id: string; worker: string }[]
}

// An image a build pushed to a registry, with the newest build of it.
export interface RegistryImage {
  repository: string
  tag: string
  digest: string
  application: BuildApplication | null
  build: string
  built_at: string
}

// A build worker's registry: `status` is its container's, from the worker's current report, null while none says.
export interface Registry {
  worker: string
  host: string
  status: string | null
  images: RegistryImage[]
}

export interface BuildsResponse {
  registries: Registry[]
  // The builds running and queued, in their turn.
  active: Build[]
  // The builds that ended, newest first.
  finished: Build[]
}

export const fetchBuilds = () => request<BuildsResponse>('GET', '/builds/')

// `removed` when it was queued, `cancelling` while it runs: it ends once its work is stopped.
export const cancelBuild = (taskId: string) =>
  request<{ outcome: 'removed' | 'cancelling' }>('POST', `/builds/${taskId}/cancel`)

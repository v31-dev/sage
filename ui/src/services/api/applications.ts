import { request } from '@/lib/api'
import { saveJson } from '@/lib/utils'
import { applicationPath, type Fields } from './_common'
import type { Build, DeployedBuild } from './builds'
import type { TaskRunTimes } from './tasks'
import type { Domain } from './domains'

// What an application runs, and how many of its containers are active; an application has no state of its own.
export interface ApplicationSummary {
  id: number
  name: string
  label: string
  description: string | null
  type: 'docker' | 'git'
  image: string | null
  repo: string | null
  container_count: number
  active_count: number
  created_at: string
  updated_at: string
}

// An application's health check: null runs its image's own; none turns it off; a custom one runs its command in a shell
// inside the container, with its timings in seconds.
export type HealthCheck =
  | { mode: 'none' }
  | {
      mode: 'custom'
      command: string
      interval: number
      timeout: number
      retries: number
      start_period: number
    }

export interface Application extends ApplicationSummary {
  path: string | null
  env: string | null
  args: string | null
  build_secrets: string | null
  command: string | null
  health_check: HealthCheck | null
  // Null for no limit; memory in MB, CPUs to one decimal.
  memory_limit_mb: number | null
  cpu_limit: number | null
  // Its containers deploy `sleep` in place of the application, for fixing their volumes.
  emergency_mode: boolean
  response_headers: {
    defaults: Record<string, string>
    changes: Record<string, string | null>
    own_allowed: string[]
  }
  project: { name: string; label: string }
  volumes: Volume[]
  files: ApplicationFile[]
  containers: Container[]
  // Its active build if queued or running (which a Deploy asked now cancels), else its newest finished build; null
  // for Docker apps or before any build.
  latest_build?: Build | null
  kept_volumes: KeptVolume[]
}

// A volume that is no longer in the application, whose data its containers' workers still have.
export interface KeptVolume {
  id: string
  // As it was last known: its newest backup's name for it, and where the worker's files say it was mounted.
  name: string | null
  path: string | null
  folders: { worker: string; container_id: string; path: string }[]
  deleting: boolean
}

export type ContainerHeadline =
  | 'active'
  | 'emergency'
  | 'inactive'
  | 'deploying'
  | 'starting'
  | 'stopping'
  | 'deleting'
  | 'backup'
  | 'restoring'
  | 'recovering'
  | 'error'
  | 'checking'

// What a container's state is, as the manager decides it: the headline, how its configuration compares with what it
// was deployed with, and for an error (or a check under way) why.
export interface ContainerView {
  headline: ContainerHeadline
  config: 'current' | 'dirty' | 'not_deployed' | 'unknown'
  reason: string | null
  detail: string | null
}

// Docker's state of the container as last read (`absent` when the worker has none), its health with the checks failed
// in a row, and how it last exited.
export interface RuntimeReading {
  state: string
  deployment_id: string | null
  health: string | null
  exit_code: number | null
  oom_killed: boolean
  failing_streak: number | null
}

// How much is known of the runtime now; the reading is current only while `knowledge` is `known`.
export interface Runtime {
  knowledge: 'unobserved' | 'known' | 'stale' | 'unreachable'
  reading: RuntimeReading | null
}

// The operations that show on a container while they run or wait.
export type ContainerOperation =
  | 'deploy'
  | 'reboot_start'
  | 'stop'
  | 'delete'
  | 'force_delete'
  | 'backup'
  | 'backup_automatic'
  | 'restore'

// The kinds of backup and restore a container's history names, the reset of one Sage stopped, and its health turning
// unhealthy and back.
type HistoryAction =
  | 'backup_stopped'
  | 'backup_live'
  | 'backup_preserve'
  | 'backup_live_automatic'
  | 'restore_stopped'
  | 'restore_live'
  | 'reset'
  | 'health'

// What people call each operation on a container and each action of its history.
export const OPERATION_LABELS: Record<ContainerOperation | HistoryAction, string> = {
  deploy: 'Deploy',
  reboot_start: 'Start after restart',
  stop: 'Stop',
  delete: 'Delete',
  force_delete: 'Delete',
  backup: 'Backup',
  backup_automatic: 'Automatic backup',
  restore: 'Restore',
  backup_stopped: 'Backup',
  backup_live: 'Backup',
  backup_preserve: 'Automatic backup',
  backup_live_automatic: 'Automatic backup',
  restore_stopped: 'Restore',
  restore_live: 'Restore',
  reset: 'Reset',
  health: 'Health',
}

// A request waiting its turn on the container, and the task it waits for (a Deploy's build).
export interface QueuedRequest {
  operation: ContainerOperation
  task_id: string
  after: string | null
}

// A step of an operation on the container; its lines are those of the task `task_id`.
export interface ContainerEvent {
  id: number
  action: string
  transition: string
  operation_id: string | null
  reason: Record<string, unknown> | null
  task_id: string | null
  // Its task's times; none for an event without a task or once the task has left the history.
  task: TaskRunTimes | null
  created_at: string
}

export interface ContainerApplication {
  name: string
  label: string
  project: { name: string; label: string }
}

// A container as a list of containers shows it.
export interface ContainerReference {
  id: string
  worker: { hostname: string; subdomain: string | null }
  application: ContainerApplication
  view: ContainerView
}

// The container's record as last read from its worker: its last successful deployment, and the outcome of its last
// intentional action (none for a container never deployed).
export interface ContainerTarget {
  kind: string
  record: {
    applied: { deployment_id: string; config_hash: string; committed_at: string } | null
    settled: { runtime_goal: string; result: string; committed_at: string } | null
  } | null
}

export interface Container extends ContainerReference {
  target: ContainerTarget
  runtime: Runtime
  restore_incident: string | null
  live: ContainerOperation | null
  queued: QueuedRequest[]
  domains: Domain[]
  // Queue scope of this container's tasks, owned by the backend.
  scope: string
  // The command a user runs in their own terminal for a shell in the running container.
  shell_command: string
  // The build a Git container's last deployment ran; null for Docker apps or containers never deployed.
  build?: DeployedBuild | null
  created_at: string
  updated_at: string
}

// The operations of a Stop and of a Delete, a forced one included.
export const PENDING_OPERATIONS: Record<'stop' | 'delete', readonly ContainerOperation[]> = {
  stop: ['stop'],
  delete: ['delete', 'force_delete'],
}

// Whether a Stop or a Delete of the container is asked and not done yet: running, waiting its turn, or failed and to be
// asked again (its headline, from the intent).
function pending(container: Container, operation: 'stop' | 'delete'): boolean {
  const operations = PENDING_OPERATIONS[operation]
  return (
    (container.live !== null && operations.includes(container.live)) ||
    container.queued.some(request => operations.includes(request.operation)) ||
    container.view.headline === (operation === 'stop' ? 'stopping' : 'deleting')
  )
}

// Why the container refuses its `request` now, as the manager does, or null when it takes it: a Stop while it is being
// deleted; a Deploy, backup or restore while it is being stopped or deleted, while one of its own operations other than
// an automatic backup or start after reboot runs, or while Sage recovers it. Worded to follow "This container is" or
// "A container is".
export function refusal(
  container: Container,
  request: 'deploy' | 'stop' | 'backup' | 'restore'
): string | null {
  if (pending(container, 'delete')) return 'being deleted'
  if (request === 'stop') return null
  if (pending(container, 'stop')) return 'being stopped'
  if (container.restore_incident) return 'awaiting acknowledgement of an incomplete restore'
  if (container.view.headline === 'recovering') return 'being recovered'
  if (
    container.live !== null &&
    container.live !== 'backup_automatic' &&
    container.live !== 'reboot_start'
  )
    return 'busy with another action'
  return null
}

// Whether the container refuses its `request` now (`refusal` says why).
export const refuses = (container: Container, request: Parameters<typeof refusal>[1]) =>
  refusal(container, request) !== null

// Whether the volume is backed up while its containers run, by its backup command, as the manager decides it.
export const backsUpLive = (volume: Volume): boolean => !!volume.backup_command

// Whether a container runs its deployment (active, or in error only because it is unhealthy) or is stopped as its
// record says (inactive), as a backup or restore takes it; null in any other state.
export function settledState(view: ContainerView): 'running' | 'stopped' | null {
  if (view.headline === 'active' || (view.headline === 'error' && view.reason === 'unhealthy'))
    return 'running'
  return view.headline === 'inactive' ? 'stopped' : null
}

// What a container must be for a restore into the volume, as the manager takes it: stopped for a volume without a
// backup command; running or stopped for one with it, and running only with a restore command.
export function restoreRule(volume: Volume): readonly ('running' | 'stopped')[] {
  if (!backsUpLive(volume)) return ['stopped']
  return volume.restore_command ? ['running'] : ['running', 'stopped']
}

// When a volume is backed up, in UTC: every few hours at a minute, or daily, weekly (1 = Monday … 7 = Sunday) or
// monthly at a time.
export type BackupSchedule =
  | { every: 'hours'; interval: number; minute: number }
  | { every: 'day'; hour: number; minute: number }
  | { every: 'week'; weekday: number; hour: number; minute: number }
  | { every: 'month'; day: number; hour: number; minute: number }

export interface Volume {
  id: string
  name: string
  path: string
  backup_schedule: BackupSchedule | null
  backup_command: string | null
  restore_command: string | null
  created_at: string
  updated_at: string
}

// A file the application's containers mount read-only at `path`, its references filled in at each deploy.
export interface ApplicationFile {
  id: string
  path: string
  content: string
  created_at: string
  updated_at: string
}

// An application as an export file holds it: its configuration, its variables with their keys and no values, its
// volumes, and its files as written (none from a release before files).
export interface ApplicationExport {
  name: string
  label: string
  description: string | null
  type: 'docker' | 'git'
  image: string | null
  repo: string | null
  path: string
  env: string | null
  args: string | null
  build_secrets: string | null
  command: string | null
  response_headers: Record<string, string | null> | null
  health_check: HealthCheck | null
  memory_limit_mb: number | null
  cpu_limit: number | null
  volumes: Pick<
    Volume,
    'name' | 'path' | 'backup_schedule' | 'backup_command' | 'restore_command'
  >[]
  files?: Pick<ApplicationFile, 'path' | 'content'>[] | null
}

export interface ApplicationExportFile {
  sage: string
  kind: 'application'
  application: ApplicationExport
}

export const fetchApplication = (project: string, name: string) =>
  request<Application>('GET', applicationPath(project, name))

export const createApplication = (project: string, data: Fields) =>
  request<Application>('POST', `/projects/${project}/applications/`, { body: data })

export const updateApplication = (project: string, name: string, data: Fields) =>
  request<Application>('PUT', applicationPath(project, name), { body: data })

export const deleteApplication = (project: string, name: string, deleteBackups = false) =>
  request<unknown>(
    'DELETE',
    applicationPath(project, name),
    deleteBackups ? { query: { delete_backups: true } } : undefined
  )

// A new application named from `label`, a copy of this one in the project named.
export const cloneApplication = (
  project: string,
  name: string,
  data: { label: string; project: string }
) => request<Application>('POST', `${applicationPath(project, name)}/clone`, { body: data })

// A new application of the project from an export file (`file`), named from `label`.
export const importApplication = (project: string, data: Fields) =>
  request<Application>('POST', `/projects/${project}/applications/import`, { body: data })

// Saved as `<project>-<application>.json`.
export const exportApplication = async (project: string, name: string) =>
  saveJson(
    `${project}-${name}.json`,
    await request<ApplicationExportFile>('GET', `${applicationPath(project, name)}/export`)
  )

// Deploy all and Stop all: one task per container.
export const deployApplication = (project: string, name: string) =>
  request<{ task_ids: string[] }>('POST', `${applicationPath(project, name)}/deploy`)

export const stopApplication = (project: string, name: string) =>
  request<{ task_ids: string[] }>('POST', `${applicationPath(project, name)}/stop`)

export const createContainer = (project: string, application: string, data: Fields) =>
  request<Container>('POST', `${applicationPath(project, application)}/containers/`, {
    body: data,
  })

const containerPath = (project: string, application: string, id: string) =>
  `${applicationPath(project, application)}/containers/${id}`

export const deployContainer = (project: string, application: string, id: string) =>
  request<{ task_id: string }>('POST', `${containerPath(project, application, id)}/deploy`)

export const stopContainer = (project: string, application: string, id: string) =>
  request<{ task_id: string }>('POST', `${containerPath(project, application, id)}/stop`)

// A Stop that also acknowledges the container's incomplete restore `incident`.
export const acknowledgeRestore = (
  project: string,
  application: string,
  id: string,
  incident: string
) =>
  request<{ task_id: string }>(
    'POST',
    `${containerPath(project, application, id)}/acknowledge-restore`,
    {
      body: { incident },
    }
  )

// `force` removes the container from Sage without cleaning up after it on a worker that can't be reached.
export const deleteContainer = (project: string, application: string, id: string, force = false) =>
  request<{ task_id: string }>('DELETE', containerPath(project, application, id), {
    query: { force: force || null },
  })

// The newest events of the container, newest first; after the event `afterId`, if given.
export const fetchContainerEvents = (
  project: string,
  application: string,
  id: string,
  afterId?: number,
  limit?: number
) =>
  request<ContainerEvent[]>('GET', `${containerPath(project, application, id)}/events`, {
    query: { after_id: afterId ?? null, limit: limit ?? null },
  })

export const createVolume = (project: string, application: string, data: Fields) =>
  request<Volume>('POST', `${applicationPath(project, application)}/volumes/`, { body: data })

export const updateVolume = (project: string, application: string, name: string, data: Fields) =>
  request<Volume>('PUT', `${applicationPath(project, application)}/volumes/${name}`, {
    body: data,
  })

export const deleteVolume = (
  project: string,
  application: string,
  name: string,
  deleteBackups = false
) =>
  request<unknown>(
    'DELETE',
    `${applicationPath(project, application)}/volumes/${name}`,
    deleteBackups ? { query: { delete_backups: true } } : undefined
  )

// Adds it to the application again as a new volume is, but with its id, and so its data.
export const addBackVolume = (project: string, application: string, id: string, data: Fields) =>
  request<Volume>('POST', `${applicationPath(project, application)}/kept-volumes/${id}`, {
    body: data,
  })

// Deletes its data in the containers given, which have to be all that keep it.
export const deleteKeptVolume = (
  project: string,
  application: string,
  id: string,
  containerIds: string[]
) =>
  request<{ task_ids: string[] }>(
    'DELETE',
    `${applicationPath(project, application)}/kept-volumes/${id}`,
    { query: { container: containerIds } }
  )

export const createApplicationFile = (project: string, application: string, data: Fields) =>
  request<ApplicationFile>('POST', `${applicationPath(project, application)}/files/`, {
    body: data,
  })

export const updateApplicationFile = (
  project: string,
  application: string,
  id: string,
  data: Fields
) =>
  request<ApplicationFile>('PUT', `${applicationPath(project, application)}/files/${id}`, {
    body: data,
  })

export const deleteApplicationFile = (project: string, application: string, id: string) =>
  request<unknown>('DELETE', `${applicationPath(project, application)}/files/${id}`)

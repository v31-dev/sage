import { request } from '@/lib/api'
import type { Fields } from './_common'
import type { Container } from './applications'
import type { Build, BuildApplication } from './builds'
import type { MetricsPoint } from './metrics'
import type { TunnelStatus } from './settings'
import type { TaskRunTimes } from './tasks'

export interface InfraContainer {
  name: string
  status: string
}

// Validity and application of one certificate on a worker.
export interface WorkerCertificate {
  covered: boolean
  synced: boolean
  expiry: string | null
  error: string | null
}

export type WorkerStatus =
  | 'online'
  | 'not ready'
  | 'offline'
  | 'broken'
  | 'checking'
  | 'adding'
  | 'repairing'
  | 'rebooting'
  | 'removing'

// A worker's state as the manager decides it, with why it is not online; `ready` while its containers can be reached.
export interface WorkerView {
  status: WorkerStatus
  reason: string | null
  detail: string | null
  ready: boolean | null
}

// What the worker's reports say: how current the newest is, whether Traefik answered on it, each service of its stack
// with its status (`missing` when it is not listed), those that do not run, and how many containers it lists.
export interface WorkerReport {
  knowledge: 'unobserved' | 'known' | 'stale'
  traefik_reachable: boolean | null
  stack_down: string[]
  stack: [string, string][]
  containers: number | null
}

export interface WorkerListItem {
  hostname: string
  // Its internal names are under `<subdomain>.int.<domain>`.
  subdomain: string | null
  // It builds applications' images and serves them to the other workers from its registry.
  builds: boolean
  view: WorkerView
  // What the manager last found of its SSH server.
  ssh: 'unobserved' | 'reachable' | 'unreachable' | 'unknown'
  // How its last setup since the manager started went; none before one ran.
  setup: string | null
  // Whether system updates requested a restart, when the worker can report it.
  restart_required: boolean | null
  report: WorkerReport
  // The worker tasks queued or running on it (adding, removing, rebooting).
  tasks: string[]
  // Its address in the tailnet, and how the manager's last ping reached it: "direct", or "relay" with its region.
  address: string | null
  path: string | null
  certificates: { worker: WorkerCertificate; discovery: WorkerCertificate }
  // The health of its own tunnel at the last Cloudflare check, and that tunnel's name.
  tunnel: TunnelStatus | null
  tunnel_name: string
  metrics: WorkerMinute | null
  // Its memory from the newest metrics, split between the host and stack's reserve and what its applications may
  // use together; null without a minute that carries its total.
  memory: { total_mb: number; reserved_mb: number; applications_mb: number } | null
  created_at: string
  updated_at: string
}

export interface WorkerEvent {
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

export const WORKER_EVENT_LABELS: Record<string, string> = {
  add: 'Add worker',
  remove: 'Remove worker',
  configure: 'Configure',
  infrastructure: 'Setup',
  repair: 'Services repair',
  reboot: 'Restart',
  connectivity: 'Connectivity',
  readiness: 'Readiness',
  ownership: 'Ownership',
  registry_cleanup: 'Registry cleanup',
  prune: 'Image prune',
  tmp_cleanup: 'Temp cleanup',
  certificates: 'Certificates',
}

export interface WorkerRegistryBuild extends Build {
  application: BuildApplication
}

export interface WorkerRegistry {
  host: string
  cleaning: boolean
  active_builds: WorkerRegistryBuild[]
  images: WorkerRegistryBuild[]
}

export interface Worker extends WorkerListItem {
  containers: Container[]
  // Why the manager would refuse its removal now (containers or internal domains on it); null when it would not.
  removal_refusal: string | null
  // Present when `builds` is enabled on this worker; null otherwise.
  registry?: WorkerRegistry | null
  // The copy of Sage's configuration it holds, as the manager last left it: when it was taken (null for none), and why it
  // isn't up to date; null until the manager has looked.
  platform_backup: PlatformCopy | null
  // The folders on it of containers no longer in Sage, kept with their files and volumes; null until the manager has
  // looked.
  kept_folders: KeptFolder[] | null
}

export interface KeptFolder {
  container_id: string
  path: string
  application: string | null
  deleting: boolean
}

export interface PlatformCopy {
  taken_at: string | null
  error: string | null
}

// A worker's newest minute of metrics, as the worker list holds it while it is recent: the minute's peaks and the
// machine's size.
export interface WorkerMinute extends MetricsPoint {
  cpu_cores: number | null
  mem_total_mb: number | null
  disk_total_gb: number | null
}

export const fetchWorkers = () => request<WorkerListItem[]>('GET', '/workers/')

export const fetchWorker = (hostname: string) => request<Worker>('GET', `/workers/${hostname}`)

// Adds a machine of the tailnet, by `host` (its name in Tailscale or its IP), as a worker, with its `subdomain`. It is set
// up in the background; the answer names the worker under its hostname, in lowercase.
export const addWorker = (data: Fields) =>
  request<{ task_id: string; hostname: string }>('POST', '/workers/', { body: data })

export const updateWorker = (hostname: string, data: Fields) =>
  request<Worker>('PUT', `/workers/${hostname}`, { body: data })

export const rebootWorker = (hostname: string) =>
  request<{ task_id: string }>('POST', `/workers/${hostname}/reboot`)

// Uses the machine that has the worker's name in Tailscale now in place of the one it had.
export const repairWorker = (hostname: string) =>
  request<{ task_id: string }>('POST', `/workers/${hostname}/repair`)

// The worker's forced setup, which writes again everything Sage keeps on it.
export const resyncWorker = (hostname: string) =>
  request<{ task_id: string }>('POST', `/workers/${hostname}/resync`)

export const deleteWorker = (hostname: string) =>
  request<{ task_id: string }>('DELETE', `/workers/${hostname}`)

// The newest events of the worker, newest first; after the event `afterId`, if given.
export const fetchWorkerEvents = (hostname: string, afterId?: number, limit?: number) =>
  request<WorkerEvent[]>('GET', `/workers/${hostname}/events`, {
    query: { after_id: afterId ?? null, limit: limit ?? null },
  })

export const cleanWorkerRegistry = (hostname: string) =>
  request<{ task_id: string }>('POST', `/workers/${hostname}/registry/cleanup`)

export const deleteKeptFolder = (hostname: string, containerId: string) =>
  request<{ task_id: string }>('DELETE', `/workers/${hostname}/kept-folders/${containerId}`)

// Whether the manager can act on the worker (matches `workable` in `app/services/workers/decisions.py`):
// SSH reachable, setup succeeded, and not being removed.
export const isWorkerWorkable = (worker: Pick<WorkerListItem, 'ssh' | 'setup' | 'view'>): boolean =>
  worker.ssh === 'reachable' && worker.setup === 'succeeded' && worker.view.status !== 'removing'

// Whether the worker answers at an address in the tailnet (matches `addressable` in `app/services/workers/decisions.py`).
export const isWorkerAddressable = (worker: Pick<WorkerListItem, 'ssh' | 'address'>): boolean =>
  worker.ssh === 'reachable' && worker.address !== null
